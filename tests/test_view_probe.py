"""Checks for the published, redacted m9 probe. Never open a question set or a live run."""

import json
from base64 import b64encode
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest


@pytest.fixture
def viewer(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "examples/phase11"))
    return import_module("view_probe")


def unpack(html: str) -> dict[str, Any]:
    before, embedded = html.split('<script type="application/json" id="payload">')
    body, after = embedded.split("</script>", 1)
    assert not any(symbol in body for symbol in "<>&")
    script = after.split("<script>")[1].split("</script>")[0]
    digest = b64encode(sha256(script.encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in before
    assert "default-src 'none'" in before and "connect-src 'none'" in before
    assert "innerHTML" not in script and "fetch(" not in script
    assert " src=" not in before + after and " href=" not in before + after
    data: dict[str, Any] = json.loads(body)
    return data


def test_render_published_m9_without_overwriting_input_or_output(
    viewer: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    original = viewer.SOURCE.read_bytes()
    output = tmp_path / "local" / "开发集.html"
    args = ["--output", str(output)]
    assert viewer.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {"questions": 20, "source_sha256": sha256(original).hexdigest()}
    html = output.read_text(encoding="utf-8")
    data = unpack(html)
    assert data["source_sha256"] == result["source_sha256"]
    assert data["local_searches"] == 100 and data["limit"] == 5
    assert "开发集" in html and "样本小" in html and "检索时间已包含重排" in html
    assert "目标段落召回" in html and "必答点覆盖" in html
    for widget in ("groups", "methods", "stages", "units", "matrix", "question", "details"):
        assert f'id="{widget}"' in html
    for widget in (
        "cutoffs",
        "rank-table",
        "reference",
        "challenger",
        "swap-pair",
        "pair-summary",
        "pair-grid",
        "pair-detail",
    ):
        assert f'id="{widget}"' in html
    assert "实际返回固定为 Top 5" in html and "Top 10 仅分析候选名次" in html
    assert "无法确认是否命中了相同段落" in html and "不作显著性判断" in html
    with pytest.raises(SystemExit) as err:
        viewer.main(args)
    assert err.value.code == 2 and output.read_text(encoding="utf-8") == html
    assert viewer.SOURCE.read_bytes() == original


def test_distinguish_question_completeness_from_target_hits_and_time(viewer: ModuleType) -> None:
    raw = json.loads(viewer.SOURCE.read_bytes())
    data = viewer.payload(viewer.SOURCE.read_bytes())
    assert [t["number"] for t in data["tasks"]] == list(range(1, 21))
    metrics = data["summary"]["all"]
    a, b = metrics["embedding"]["top_k"], metrics["rerank"]["top_k"]
    assert a["target_hits"] == b["target_hits"] == 20
    assert (a["covered"], b["covered"], b["required"]) == (34, 29, 51)
    assert (b["complete"], b["partial"], b["miss"]) == (10, 5, 5)
    # One of two alternative paragraphs is enough to cover the only required point.
    third = data["tasks"][2]["results"]["bm25"]["top_k"]
    assert third["target_hits"] == 1 < third["targets"] == 2
    assert third["outcome"] == "complete" and third["covered"] == third["required"] == 1
    for group, size in (("all", 20), ("fact_check", 12), ("synthesis", 8)):
        for key, result in data["summary"][group].items():
            recorded = raw["summary"][group][key]
            assert result["search_ms"] == recorded["search_ms"]
            assert result["rerank_ms"] == recorded["rerank_ms"] <= recorded["search_ms"]
            assert result["setup_ms"] == recorded["setup_ms"]
            for stage in ("top_k", "candidates"):
                s = result[stage]
                assert s["complete"] + s["partial"] + s["miss"] == size
                assert s["mrr"] == recorded[stage]["mrr"]


def test_rank_slices_are_reproducible_and_keep_misses_and_real_cutoff(viewer: ModuleType) -> None:
    # Both redacted recordings have the same sample. Rendering each preserves n=20.
    first, second = [
        unpack(viewer.render(viewer.payload(path.read_bytes())))
        for path in (viewer.SOURCE, viewer.SOURCE.with_name("m9-replay.json"))
    ]
    assert first["source_sha256"] != second["source_sha256"]
    assert first["ranks"] == second["ranks"]
    for group, n in (("all", 20), ("fact_check", 12), ("synthesis", 8)):
        tasks = [t for t in first["tasks"] if group == "all" or t["category"] == group]
        profiles = first["ranks"][group]
        assert list(profiles) == ["1", "3", "5", "10"]
        for cutoff, profile in profiles.items():
            assert set(profile) == {"hits", "targets", "pairs"}
            assert len(profile["targets"]) == n
            assert len(profile["pairs"]) == 20
            for method, counts in profile["hits"].items():
                actual = [t["results"][method] for t in tasks]
                assert profile["targets"] == [r["top_k"]["targets"] for r in actual]
                assert counts == [
                    sum(1 for i in r["candidates"]["target_ranks"] if i and i <= int(cutoff))
                    for r in actual
                ]
                if cutoff == "5":
                    assert counts == [r["top_k"]["target_hits"] for r in actual]
            for pair in profile["pairs"].values():
                assert pair["improved"] + pair["tied"] + pair["regressed"] == n
                assert (pair["interval"] is not None) == (n == 20)
    overall = first["ranks"]["all"]
    assert sum(overall["5"]["targets"]) == 39
    assert [sum(s["hits"]["rerank"]) for s in overall.values()] == [4, 14, 20, 28]
    assert [sum(s["hits"]["rrf"]) for s in overall.values()] == [4, 10, 15, 19]
    # Question 15 includes rank 10 exactly. Question 6 has a late match and two misses.
    assert [s["hits"]["rerank"][14] for s in overall.values()] == [0, 0, 2, 4]
    assert overall["10"]["hits"]["rerank"][5] == 0 and overall["10"]["targets"][5] == 3


def test_pairs_use_questions_as_units_and_keep_ties_when_resampling(viewer: ModuleType) -> None:
    raw = json.loads(viewer.SOURCE.read_bytes())
    raw["tasks"].reverse()
    data = viewer.payload(json.dumps(raw).encode())
    assert data["bootstrap"] == {"seed": 2026, "resamples": 2000}
    ranks = data["ranks"]
    pairs = ranks["all"]["5"]["pairs"]
    rr = pairs["rrf/rerank"]
    assert (rr["improved"], rr["tied"], rr["regressed"]) == (7, 10, 3)
    assert rr["mean"] == pytest.approx(17 / 120)
    assert rr["mean"] != pytest.approx((20 - 15) / 39)
    assert rr["interval"] == pytest.approx((-0.025, 19 / 60))
    for key, p in pairs.items():
        a, b = key.split("/")
        inverse = pairs[f"{b}/{a}"]
        assert p["improved"] == inverse["regressed"] and p["tied"] == inverse["tied"]
        assert p["mean"] == pytest.approx(-inverse["mean"])
        assert p["interval"] == pytest.approx(tuple(-x for x in reversed(inverse["interval"])))
    # Both strategies hit 20 / 39. This does not imply a tie on each question.
    eq = pairs["embedding/rerank"]
    assert (eq["improved"], eq["tied"], eq["regressed"]) == (3, 13, 4)
    assert eq["mean"] == pytest.approx(1 / 240)
    single = ranks["fact_check"]["5"]["pairs"]["rrf/rerank"]
    multi = ranks["synthesis"]["5"]["pairs"]["rrf/rerank"]
    assert (single["improved"], single["tied"], single["regressed"]) == (4, 7, 1)
    assert (multi["improved"], multi["tied"], multi["regressed"]) == (3, 3, 2)
    assert single["interval"] is multi["interval"] is None
    assert viewer.paired_interval((0.0,) * 20) == (0.0, 0.0)


def test_view_filters_unknown_content_and_never_executes_embedded_text(
    viewer: ModuleType, tmp_path: Path
) -> None:
    text = '</script><img src="invalid"> PRIVATE & \u2028'
    raw = json.loads(viewer.SOURCE.read_bytes())
    raw["runtime"]["secret"] = raw["tasks"][0]["question"] = text
    raw["tasks"][0]["results"]["rrf"]["top_k"]["leak"] = text
    path = tmp_path / "probe.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    output = tmp_path / "report.html"
    assert viewer.main(["--input", str(path), "--output", str(output)]) == 0
    html = output.read_text(encoding="utf-8")
    assert "PRIVATE" not in html
    assert unpack(html)["source_sha256"] == sha256(path.read_bytes()).hexdigest()
    assert unpack(viewer.render({"example": text})) == {"example": text}


@pytest.mark.parametrize(
    ("keys", "bad"),
    [
        (("mode",), "live"),
        (("dataset",), "holdout"),
        (("paid_requests",), False),
        (("local_searches",), 99),
        (("limit",), 6),
        (("tasks", 0, "results", "rerank", "pairs"), 0),
        (("tasks", 1, "results", "embedding", "encoded_queries"), 2),
        (("summary", "all", "embedding", "encoded_passages"), 0),
        (("tasks", 1, "number"), 1),
        (("tasks", 1, "category"), "unknown"),
        (("tasks", 0, "results", "rerank", "search_ms"), 1),
        (("tasks", 0, "results", "embedding", "top_k", "target_ranks"), [0]),
        (("tasks", 1, "results", "rerank", "candidates", "target_ranks"), [1, 2, 5]),
        (("tasks", 1, "results", "rerank", "candidates", "target_ranks"), [1, 2, 2]),
        (("tasks", 5, "results", "rerank", "candidates", "target_ranks"), [None, 28, None]),
        (("tasks", 0, "results", "embedding", "top_k", "coverage"), float("nan")),
        (("tasks", 2, "results", "bm25", "top_k", "outcome"), "partial"),
        (("summary", "all", "rrf", "candidates", "required"), 1),
        (("summary", "synthesis", "bm25", "top_k", "complete"), 10),
        (("summary", "fact_check", "rerank", "search_ms"), 0),
    ],
)
def test_reject_inconsistent_or_inapplicable_archives(
    viewer: ModuleType,
    keys: tuple[str | int, ...],
    bad: object,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "PRIVATE.json"
    output = tmp_path / "report.html"
    raw = json.loads(viewer.SOURCE.read_bytes())
    item = raw
    for key in keys[:-1]:
        item = item[key]
    item[keys[-1]] = bad
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(SystemExit) as err:
        viewer.main(["--input", str(path), "--output", str(output)])
    assert err.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out and "PRIVATE" not in captured.err
    assert not output.exists()


def test_verify_replay_ignores_elapsed_time_but_binds_strategy(
    viewer: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    published = viewer.SOURCE.with_name("m9-replay.json")
    assert viewer.main(["--compare", str(published)]) == 0
    comparison = json.loads(capsys.readouterr().out)
    assert comparison["local_searches_per_record"] == 100
    assert comparison["same_controls_counts_and_target_ranks"]
    assert not comparison["same_input_bytes"] and comparison["same_runtime_versions"]
    replay = tmp_path / "replay.json"
    raw = json.loads(viewer.SOURCE.read_bytes())
    raw["model_load_ms"] += 1
    raw["runtime"]["numpy"] = "OTHER"
    replay.write_text(json.dumps(raw), encoding="utf-8")
    assert viewer.main(["--compare", str(replay)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["same_controls_counts_and_target_ranks"]
    assert not result["same_input_bytes"] and not result["same_runtime_versions"]
    raw["profiles"]["rrf"]["rrf_k"] = 99
    replay.write_text(json.dumps(raw), encoding="utf-8")
    assert viewer.main(["--compare", str(replay)]) == 1
    assert not json.loads(capsys.readouterr().out)["same_controls_counts_and_target_ranks"]
