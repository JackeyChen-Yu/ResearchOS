"""Synthetic paired archives. No dataset, generation, network or saved runs."""

import json
from pathlib import Path
from uuid import uuid4

import pytest
from test_compare_live_runs import archive, change

from researchos.evaluation.batch import batch_fields, digest_json, read_plan
from researchos.storage import write_json


@pytest.fixture
def tool(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    import compare_live_runs

    return compare_live_runs


@pytest.fixture
def pair(tmp_path):
    return archive(tmp_path / "a", "baseline"), archive(tmp_path / "b", "bm25")


def read(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def save(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_run_identities_count_opaque_paths_and_reject_conflicts_across_repeats_and_arms(tool, pair):
    left, right = pair
    first = str(uuid4())
    path = left / "per_task.jsonl"
    rows = read(path)
    assert rows[2]["strategy"] == rows[3]["strategy"] == "A1"
    rows[2]["report"] = f"tasks/private-00/A1/1/{first}/report.json"
    rows[2]["trace"] = f"tasks\\private-00\\A1\\1\\{first}\\events.jsonl"
    save(path, rows)
    summary = tool.compare(left, right)
    assert summary["run_uuids_checked"] == 1 and summary["run_uuids_unavailable"] == 15
    assert first not in json.dumps(summary)
    rows[3]["report"] = f"tasks/private-00/A1/2/{first}/report.json"
    save(path, rows)
    with pytest.raises(ValueError, match="UUID 重复"):
        tool.Archive.read(left)
    rows[3]["report"] = None
    rows[2]["trace"] = f"{uuid4()}/events.jsonl"
    save(path, rows)
    with pytest.raises(ValueError, match="UUID 不一致"):
        tool.Archive.read(left)
    rows[2]["trace"] = None
    save(path, rows)
    other = right / "per_task.jsonl"
    candidate = read(other)
    other_a1 = next(r for r in candidate if r["strategy"] == "A1")
    other_a1.update(report=None, trace=f"{first.upper()}/events.jsonl")
    save(other, candidate)
    with pytest.raises(ValueError, match="UUID 重复"):
        tool.compare(left, right)


@pytest.mark.parametrize(
    ("version", "stop", "failure"),
    [
        ("phase11-v3", "planner_unconfirmed", "规划请求未确认"),
        ("phase11-v3", "critic_unconfirmed", "证据审查请求未确认"),
        ("phase11-v3", "writer_failed", "模型写作失败"),
        ("phase11-v4", "researcher_unconfirmed", "检索工具选择请求未确认"),
        ("phase11-v4", "verify_unconfirmed", "主张核验请求未确认"),
    ],
)
def test_historical_and_current_unavailable_answers_keep_strict_validation(
    tool, pair, version, stop, failure
):
    left, _ = pair
    change(left, scoring_version=version)
    path = left / "per_task.jsonl"
    rows = read(path)
    rows[1].update(stop_reason=stop, failures=[failure], citation_valid=0, citation_total=0)
    save(path, rows)
    assert not tool.load_review_archive(left)[1][1].answer_available
    for conflict in (dict(semantic_calls=1), dict(citation_total=1), dict(failures=["检索缺失"])):
        save(path, [rows[0], {**rows[1], **conflict}, *rows[2:]])
        with pytest.raises(ValueError, match=failure):
            tool.load_review_archive(left)


def test_disjoint_missingness_has_no_common_repeats_or_complete_tasks(tool, pair):
    left, right = pair
    for repeat, root in enumerate(pair, 1):
        path = root / "retrieval.jsonl"
        save(path, [r for r in read(path) if r["repeat"] == repeat])
    report = tool.compare(left, right)
    assert "paper_groups" in report["unavailable_controls"]
    overall = report["strategies"]["F"]["overall"]
    assert overall["alignment"]["returned_recall"] == {
        "both_valid": 0,
        "baseline_only": 2,
        "candidate_only": 2,
        "neither_valid": 0,
        "complete_tasks": 0,
    }
    assert overall["macro_delta_pp"]["returned_recall"] is None
    assert overall["alignment"]["strict_success"]["complete_tasks"] == 2
    assert overall["strict_delta_pp"] == 25


def test_incomplete_repeats_are_not_counted_as_complete_tasks(tool, pair):
    for root in pair:
        path = root / "retrieval.jsonl"
        save(path, [r for r in read(path) if r["task_id"] == "private-00" or r["repeat"] == 1])
    report = tool.compare(*pair)["strategies"]["F"]
    stats = report["overall"]["alignment"]["candidate_recall"]
    assert stats["complete_tasks"] == 1 and stats["both_valid"] == 3 and stats["neither_valid"] == 1
    assert (
        report["by_category"]["synthesis"]["alignment"]["candidate_recall"]["complete_tasks"] == 0
    )
    assert report["overall"]["macro_delta_pp"]["candidate_recall"] is None


@pytest.mark.parametrize(
    "conflict",
    [
        {"normalized_success": False},
        {"citation_valid": 1, "citation_total": 3},
        {"matched": []},
        {"normalized_matched": []},
        {"normalized_matched": ["unrelated"]},
        {"evidence_required": 1, "citation_valid": 0, "citation_total": 0},
        {"evidence_required": 1, "retrieved": []},
        {"abstention_expected": True, "abstained": False},
        {"success": False, "failures": ["状态错误"]},
        {"success": False, "failures": ["超预算或缺少用量"]},
        {"success": False, "failures": ["引用无法定位"]},
        {"success": False, "failures": ["结论越界"]},
        {"success": False, "failures": ["必答点缺失或引用不支撑"], "citation_total": 3},
    ],
)
def test_resealed_contradictory_success_never_changes_a_paired_rate(tool, tmp_path, conflict):
    left = archive(tmp_path / "left", "baseline", bound=True)
    right = archive(tmp_path / "right", "bm25", bound=True)
    path = left / "per_task.jsonl"
    rows = read(path)
    assert rows[0]["success"] and rows[0]["normalized_success"]
    rows[0].update(conflict)
    save(path, rows)
    change(left, **batch_fields(left, read_plan(left / "batch.json")))
    with pytest.raises(ValueError, match="通过记录"):
        tool.compare(left, right)


def test_normalized_only_success_and_absent_legacy_fields_are_distinct(tool, pair):
    left, right = pair
    path = left / "per_task.jsonl"
    rows = read(path)
    rows[0].update(success=False, failures=["必答点缺失或引用不支撑"], matched=[])
    for name in ("matched", "normalized_matched", "normalized_success", "citation_total"):
        del rows[4][name]
    save(path, rows)
    result = tool.compare(left, right)["strategies"]["F"]
    first = result["paired_attempts"][0]["baseline"]
    assert first["normalized_success"] and not first["success"]
    legacy = result["paired_attempts"][2]["baseline"]
    assert legacy["success"] and legacy["normalized_success"] is None
    assert legacy["citation_validity"] is None
    assert result["overall"]["baseline"]["strict_success"]["known_denominator"] == 4


def test_shared_missing_usage_masks_logical_budget_only_and_preserves_over_limit(tool, pair):
    left, right = pair
    path = left / "per_task.jsonl"
    rows = read(path)
    rows[0]["usage"].update(model_calls_without_usage=1, input_tokens=None, output_tokens=None)
    control = rows[2]
    control["usage"].update(rounds=1, active_seconds=1, token_budget_accounted=3000)

    def report():
        save(path, rows)
        return tool.compare(left, right)["strategies"]["A1"]

    # Legacy F has one unknown call. Which round it belongs to is unrecorded.
    result = report()
    first = result["paired_attempts"][0]["baseline"]
    assert first["budget_status"] == "unknown"
    assert first["shared_model_calls_without_usage"] is None
    assert result["overall"]["baseline"]["usage"]["shared_model_calls_without_usage"] is None
    # Newer snapshots distinguish a missing prefix receipt from a missing later call.
    control["usage"]["shared_model_calls_without_usage"] = 0
    assert report()["paired_attempts"][0]["baseline"]["budget_status"] == "within_limits"
    control["usage"]["shared_model_calls_without_usage"] = 1
    result = report()
    first = result["paired_attempts"][0]["baseline"]
    assert first["budget_status"] == "unknown" and first["model_calls_without_usage"] == 0
    assert first["shared_model_calls_without_usage"] == 1
    totals = result["overall"]["baseline"]["usage"]
    assert totals["shared_model_calls_without_usage"] == 1
    assert totals["input_tokens"] == 120 and totals["output_tokens"] == 44
    assert totals["model_calls"] == totals["shared_model_calls"] == 8
    control.update(success=False, normalized_success=False, failures=["超预算或缺少用量"])
    control["usage"]["rounds"] = 4
    assert report()["paired_attempts"][0]["baseline"]["budget_status"] == "over_limit"


@pytest.mark.parametrize("full,prefix", [(0, 1), (4, 1), (4, 3), (0, True)])
def test_impossible_shared_missing_usage_is_rejected(tool, pair, full, prefix):
    left, right = pair
    path = left / "per_task.jsonl"
    rows = read(path)
    rows[0]["usage"]["model_calls_without_usage"] = full
    rows[2]["usage"]["shared_model_calls_without_usage"] = prefix
    save(path, rows)
    with pytest.raises(ValueError, match="用量"):
        tool.compare(left, right)


@pytest.mark.parametrize(
    "extra",
    [
        {"model_calls": 17},  # Plus two from F, beyond the limit of 18.
        {"local_tool_calls": 6},  # Plus one from F.
        {"rounds": 4},
        {"active_seconds": 120.01},
        {"token_budget_accounted": 250001},
    ],
)
def test_logical_budget_is_per_attempt_and_keeps_real_failures(tool, pair, extra):
    left, right = pair
    path = left / "per_task.jsonl"
    rows = read(path)
    row = rows[2]
    assert row["strategy"] == "A1" and row["success"]
    row["usage"].update(extra)
    save(path, rows)
    change(left, candidate_requests=sum(r["usage"]["model_calls"] for r in rows))
    with pytest.raises(ValueError, match="预算"):
        tool.compare(left, right)
    row.update(success=False, normalized_success=False, failures=["超预算或缺少用量"])
    save(path, rows)
    result = tool.compare(left, right)["strategies"]["A1"]
    assert result["paired_attempts"][0]["baseline"]["budget_status"] == "over_limit"
    summary = result["overall"]["baseline"]
    assert summary["strict_success"]["known_denominator"] == 4
    assert summary["strict_success"]["known_numerator"] == 1
    assert summary["budget_statuses"] == {"over_limit": 1, "unknown": 3}


def test_known_limits_allow_shared_prefix_without_double_charging_tokens(tool, pair):
    left, right = pair
    path = left / "per_task.jsonl"
    rows = read(path)
    rows[2]["usage"].update(
        model_calls=16,
        local_tool_calls=5,
        rounds=3,
        token_budget_accounted=250000,
        active_seconds=120,
    )
    save(path, rows)
    change(left, candidate_requests=sum(r["usage"]["model_calls"] for r in rows))
    report = tool.compare(left, right)
    row = report["strategies"]["A1"]["paired_attempts"][0]["baseline"]
    assert row["budget_status"] == "within_limits"
    assert row["model_calls"] == 16 and row["shared_model_calls"] == 2


def test_estimated_token_reservation_is_not_measured_usage(tool, pair):
    left, right = pair
    path = left / "per_task.jsonl"
    rows = read(path)
    usage = rows[0]["usage"]
    usage.update(
        rounds=1,
        active_seconds=1,
        token_budget_accounted=3000,
        model_calls_without_usage=1,
        input_tokens=None,
        output_tokens=None,
    )
    save(path, rows)
    result = tool.compare(left, right)["strategies"]["F"]
    assert result["paired_attempts"][0]["baseline"]["budget_status"] == "unknown"
    assert result["overall"]["baseline"]["usage"]["input_tokens"] is None
    assert result["overall"]["baseline"]["usage"]["model_calls"] == 16
    usage.update(
        model_calls_without_usage=0, input_tokens=0, output_tokens=0, token_budget_accounted=0
    )
    save(path, rows)
    result = tool.compare(left, right)["strategies"]["F"]
    assert result["paired_attempts"][0]["baseline"]["budget_status"] == "within_limits"


@pytest.mark.parametrize(
    "extra",
    [
        {"token_budget_accounted": 40},  # Known new input/output tokens already sum to 41.
        {"input_tokens": 250000},
        {"rounds": True},
        {"active_seconds": "5"},
    ],
)
def test_invalid_known_usage_does_not_become_an_unknown_success(tool, pair, extra):
    left, right = pair
    path = left / "per_task.jsonl"
    rows = read(path)
    rows[0]["usage"].update(extra)
    save(path, rows)
    with pytest.raises(ValueError, match="预算"):
        tool.compare(left, right)


def test_bound_journal_checks_each_repeat_even_when_totals_match(tool, tmp_path):
    left = archive(tmp_path / "left", "baseline", bound=True)
    right = archive(tmp_path / "right", "bm25", bound=True)
    path = right / "progress.json"
    original = path.read_bytes()
    for field in ("model_calls", "shared_model_calls", "execution_error"):
        progress = json.loads(original)
        first, second = (1, 3) if field == "shared_model_calls" else (0, 2)
        if field == "execution_error":
            progress["steps"][first][field] = True
        else:
            progress["steps"][first][field] += 1
            progress["steps"][second][field] -= 1
        del progress["snapshot_sha256"]
        write_json(path, {**progress, "snapshot_sha256": digest_json(progress)})
        change(right, **batch_fields(right, read_plan(right / "batch.json")))
        with pytest.raises(ValueError, match="进度"):
            tool.compare(left, right)


def test_matching_budget_maps_cannot_hide_a_different_bound_task_order(tool, tmp_path):
    left = archive(tmp_path / "left", "baseline", bound=True)
    right = archive(tmp_path / "right", "bm25", bound=True)
    budget_keys = list(json.loads((right / "manifest.json").read_bytes())["task_budgets"])
    plan = read_plan(right / "batch.json")
    del plan["batch_sha256"]
    plan["task_order_sha256"] = digest_json(budget_keys[::-1])
    plan["batch_sha256"] = digest_json(plan)
    write_json(right / "batch.json", plan)
    path = right / "progress.json"
    progress = json.loads(path.read_bytes())
    del progress["snapshot_sha256"]
    progress["batch_sha256"] = plan["batch_sha256"]
    write_json(path, {**progress, "snapshot_sha256": digest_json(progress)})
    change(right, **batch_fields(right, plan))
    with pytest.raises(ValueError, match="配置不一致"):
        tool.compare(left, right)


def test_legacy_and_bound_archives_do_not_share_provenance(tool, tmp_path):
    left = archive(tmp_path / "left", "baseline", bound=True)
    right = archive(tmp_path / "right", "bm25")
    meta = json.loads((left / "manifest.json").read_bytes())
    change(right, **{k: meta[k] for k in tool.CONTROLS})
    with pytest.raises(ValueError, match="配置不一致"):
        tool.compare(left, right)


def test_method_cannot_change_when_recall_unavailable(tool, pair):
    left, right = pair
    path = right / "retrieval.jsonl"
    rows = read(path)
    rows[0]["recall"] = None
    rows[0]["trace"]["searches"][0]["method"] = "lexical"
    save(path, rows)
    with pytest.raises(ValueError, match="检索方式"):
        tool.compare(left, right)


def test_bm25_cannot_use_a_dense_channel_or_different_depth(tool, pair):
    left, right = pair
    path = right / "retrieval.jsonl"
    rows = read(path)
    for row in rows:
        search = row["trace"]["searches"][0]
        search["channels"] = dict(
            bm25=search["candidate_ids"],
            embedding=[],
            depth=32,
            rrf_k=None,
            encoded_passages=0,
            encoded_queries=0,
        )
    save(path, rows)
    assert tool.compare(left, right)["full_split"]
    channels = rows[0]["trace"]["searches"][0]["channels"]
    original = channels.copy()
    for drift in (
        {"embedding": channels["bm25"]},
        {"rrf_k": 60},
        {"bm25": []},
        {"depth": 10},
    ):
        channels.update({**original, **drift})
        save(path, rows)
        with pytest.raises(ValueError, match="检索方式"):
            tool.compare(left, right)


def test_missing_a1_parent_is_not_an_independent_success(tool, pair):
    left, right = pair
    path = left / "per_task.jsonl"
    rows = read(path)
    rows[2]["shared_from"] = None
    save(path, rows)
    change(left, shared_prefixes=3)
    with pytest.raises(ValueError, match="共享"):
        tool.compare(left, right)


@pytest.mark.parametrize("all_repeats", [False, True])
def test_same_task_requires_same_target_identity_within_and_across_arms(tool, pair, all_repeats):
    left, right = pair
    path = left / "retrieval.jsonl"
    rows = read(path)
    # Adding an alternative passage changes recall from 1/1 to 1/2 while
    # leaving the number of required aspects and the search unchanged.
    for row in rows if all_repeats else rows[:1]:
        row["target_ids"]["private-alternative"] = "ev-" + "b" * 16
        row["outcomes"]["private-alternative"] = "not_retrieved"
        row["counts"]["not_retrieved"] = 1
        row["ranks"]["private-alternative"] = [None]
        row["recall"].update(targets=2, candidate_recall=0.5, recall_at_k=0.5)
    save(path, rows)
    with pytest.raises(ValueError, match="证据目标") as error:
        tool.compare(left, right)
    assert "private" not in str(error.value)


def test_a1_shared_searches_must_match_their_f_prefix(tool, pair):
    left, right = pair
    path = right / "retrieval.jsonl"
    rows = read(path)
    shared = rows[2]["trace"]["searches"][0]
    assert shared["shared"] is True
    for field in ("candidate_ids", "returned_ids", "merged_ids"):
        shared[field].append("ev-" + "c" * 16)
    save(path, rows)
    with pytest.raises(ValueError, match="共享"):
        tool.compare(left, right)
