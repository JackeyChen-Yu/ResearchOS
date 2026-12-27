"""Temporary contract fixtures only. No human work, private archives or model calls."""

import json
import sys
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
from test_check_qasper_batch import archived as archived
from test_check_qasper_batch import frozen as frozen
from test_check_qasper_batch import labels as labels
from test_check_qasper_batch import respond
from test_check_qasper_batch import setup as setup
from test_compare_live_runs import pair as pair

from researchos.evaluation import batch, quality
from researchos.evaluation.batch import preview, read_record, save_plan
from researchos.evaluation.dataset import file_hash
from researchos.evaluation.formal import PlannedLaunch, receipt
from researchos.evaluation.quality import evaluate
from researchos.persistence.sqlite_paths import windows_path
from researchos.storage import write_json

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks"))
import export_qasper_acceptance as tool  # noqa: E402
from build_qasper_holdout import LEGACY_SHA256  # noqa: E402
from check_qasper_batch import inspect_batch  # noqa: E402
from compare_live_runs import Archive as Comparable  # noqa: E402

type Archive = tuple[Path, list[str]]
type Pair = tuple[Path, Path]
type Row = dict[str, Any]


def rows(path: Path) -> list[Row]:
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def save(path: Path, values: list[Row]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in values), encoding="utf-8")


def test_missing_trace_unknown_usage_and_failed_attempts_stay_visible(pair: Pair) -> None:
    root, _ = pair
    path = root / "per_task.jsonl"
    values = rows(path)
    values[1].update(
        failures=["状态错误", "PRIVATE traceback"],
        stop_reason="PRIVATE path",
        semantic_error="PRIVATE error",
    )
    values[1]["usage"]["model_calls_without_usage"] = 1
    values[3]["usage"]["shared_model_calls_without_usage"] = 1
    save(path, values)
    write_json(root / "manifest.json", {**read_record(root / "manifest.json"), "system_errors": 1})
    trace = root / "retrieval.jsonl"
    save(trace, [r for r in rows(trace) if r["task_id"] == values[4]["task_id"]])
    report = tool.export(root)
    assert report["inspection"]["scope"] == "legacy"
    assert "private" not in json.dumps(report).lower()
    assert report["attempts"][1]["stop_reason"] is None
    assert report["attempts"][1]["failures"] == ["状态错误", "other"]
    assert report["attempts"][0]["ratios"]["returned_recall"] is None
    assert report["attempts"][0]["ratios"]["retrieved_aspects"] == (1, 1)
    stats = report["overall"]
    assert stats["questions"] == 2 and stats["attempts"] == 8 and stats["failed_attempts"] == 4
    assert stats["ratios"]["strict_success"]["known_denominator"] == 8
    assert stats["ratios"]["citation_validity"]["unknown_attempts"] == 1
    assert stats["ratios"]["citation_validity"]["known_denominator"] == 13
    for metric in ("candidate_recall", "returned_recall", "returned_aspects"):
        assert stats["ratios"][metric] == dict(
            known_numerator=4,
            known_denominator=4,
            unknown_attempts=4,
            zero_denominators=0,
            macro=None,
        )
    assert stats["usage_unknown_attempts"]["input_tokens"] == 1
    assert stats["usage"]["model_calls_without_usage"] == 1
    assert stats["usage"]["shared_model_calls_without_usage"] == 1
    assert report["strategies"]["A1"]["usage"]["input_tokens"] == 120
    assert report["costs"]["new_requests"] == 24 and report["costs"]["shared_requests"] == 8
    assert report["costs"]["total_input_tokens"] is report["costs"]["total_output_tokens"] is None
    assert stats["blind_review"]["status"] == "pending"


def test_missing_or_inconsistent_attempt_rejects_whole_export(pair: Pair) -> None:
    root, _ = pair
    path = root / "per_task.jsonl"
    items = rows(path)
    for replacement in ([], [items[1]], [{**items[0], "category": "synthesis"}]):
        save(path, replacement + items[1:])
        with pytest.raises(ValueError):
            tool.export(root)


def test_label_check_alone_never_establishes_formal_provenance(
    archived: Archive, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root, args = archived
    assert tool.export(root)["inspection"]["scope"] == "archive_only"
    dest = tmp_path / "PRIVATE-export.json"
    tool.main([*args, "--output", str(dest)])
    info = json.loads(capsys.readouterr().out)
    assert info["scope"] == "not_ready" and info["blind_review"] == "pending"
    assert not info["verified"] and info["export_sha256"] == file_hash(dest)
    report = read_record(dest)
    assert report["inspection"]["confirmed"] == 2
    assert report["inspection"]["label_receipt_status"] == "missing"
    assert report["overall"]["blind_review"]["passed"] is None
    assert report["costs"]["new_requests"] == 14 and report["costs"]["shared_requests"] == 6
    assert report["costs"]["total_input_tokens"] == 14 * 20
    assert report["overall"]["ratios"]["strict_success"]["known_denominator"] == 4
    assert all(r["human_success"] is None for r in report["attempts"])
    for banned in (
        "private",
        "0000.000",
        "deepseek",
        "question_id",
        "task_id",
        "endpoint",
        "review_id",
        "ev-",
        "http",
        "p001",
        "grader_only",
    ):
        assert banned not in (dest.read_text(encoding="utf-8") + json.dumps(info)).lower()
    tool.main([*args, "--verify", str(dest)])
    assert json.loads(capsys.readouterr().out)["verified"] is True
    for action in (["--output", str(dest)], ["--output", str(root / "public.json")]):
        with pytest.raises(SystemExit):
            tool.main([*args, *action])
        assert "PRIVATE" not in capsys.readouterr().err
    assert file_hash(dest) == info["export_sha256"] and not (root / "public.json").exists()
    report["inspection"]["scope"] = "formal_checked"
    write_json(dest, report)
    with pytest.raises(SystemExit):
        tool.main([*args, "--verify", str(dest)])
    assert "PRIVATE" not in capsys.readouterr().err


@pytest.mark.parametrize("version", ["phase11-v3", "phase11-v4"])
def test_historical_format_is_only_accepted_for_the_bound_v3_source(
    tmp_path: Path,
    setup: tuple[Any, ...],
    version: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data, options, _, review, _ = setup
    plan, proof = tmp_path / "budget.json", tmp_path / "proof.json"
    root = tmp_path / "fixture"
    with (
        monkeypatch.context() as patch,
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
    ):
        patch.setattr(batch, "SCORING_VERSION", version)
        patch.setattr(quality, "score", partial(quality.score, scoring_version=version))
        save_plan(plan, preview(data, data.tasks, ("A1", "F"), **options))
        save_plan(proof, receipt(inspect_batch(data.root, "PRIVATE-reviewer", plan, review=review)))
        evaluate(
            root,
            data,
            data.tasks,
            ("A1", "F"),
            mode="live",
            client=client,
            launch=PlannedLaunch(windows_path(plan), labels=proof),
            **options,
        )
    args = [
        "--archive",
        str(root),
        "--plan",
        str(plan),
        "--dataset",
        str(data.root),
        "--reviewer",
        "PRIVATE-reviewer",
        "--review",
        str(review),
    ]
    target = tmp_path / "existing.json"
    tool.main([*args, "--output", str(target)])
    info = json.loads(capsys.readouterr().out)
    assert info["scoring_version"] == version and not info["historical_format"]
    assert info["scope"] == ("historical_checked" if version == "phase11-v3" else "formal_checked")
    report = read_record(target)
    old = report["inspection"]
    assert old.pop("scoring_version") == version
    old["scope"] = "formal_checked"
    target.write_bytes(
        (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
    )
    verify = [*args, "--verify", str(target)]
    if version == "phase11-v3":
        tool.main(verify)
        info = json.loads(capsys.readouterr().out)
        assert info["verified"] and info["historical_format"]
        assert info["scoring_version"] == version and info["scope"] == "historical_checked"
        assert info["export_sha256"] == file_hash(target)
        target.write_bytes(target.read_bytes() + b" ")
    with pytest.raises(SystemExit):
        tool.main(verify)


@pytest.mark.parametrize("judge", [False, True])
def test_formal_accounting_and_answer_review_are_independent(
    tmp_path: Path, setup: tuple[Any, ...], judge: bool
) -> None:
    root = tmp_path / "fixture"
    data, opts, plan, review, _ = setup
    if judge:
        opts["judge"] = True
        plan = tmp_path / "judge-plan.json"
        save_plan(plan, preview(data, data.tasks, ("A1", "F"), **opts))
    params: Row = dict(dataset=data.root, reviewer="PRIVATE-reviewer", plan=plan, review=review)
    doc = tmp_path / "labels.json"
    save_plan(doc, receipt(inspect_batch(**params)))
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        evaluate(
            root,
            data,
            data.tasks,
            ("A1", "F"),
            mode="live",
            client=client,
            launch=PlannedLaunch(windows_path(plan), labels=doc),
            **opts,
        )
    report = tool.export(root, **params)
    assert report["inspection"]["scope"] == "formal_checked"
    assert not report["inspection"]["chronology_verified"]
    assert report["overall"]["blind_review"]["status"] == "pending"
    assert all(r["label_status"] == "draft" for r in report["attempts"])
    pending: Row = {**params, "review": None}
    assert tool.export(root, **pending)["inspection"]["scope"] == "not_ready"
    light = tool.export(root)
    assert light["inspection"]["scope"] == "archive_only"
    if judge:
        assert light["costs"]["judge_input_tokens"] is None
        costs = report["costs"]
        assert (
            costs["judge_requests"] > 0
            and costs["judge_input_tokens"] == costs["judge_requests"] * 20
        )
        assert costs["total_input_tokens"] == costs["new_requests"] * 20
        path = next((root / "judge-traces").glob("*.jsonl"))
        events = rows(path)
        call = next(e for e in events if e["event_type"] == "model_finished")
        del call["usage"]["input_tokens"]
        save(path, events)
        changed = tool.export(root, **params)
        assert changed["inspection"]["scope"] == "not_ready"
        assert changed["costs"]["judge_calls_without_usage"] == 1
        assert changed["costs"]["total_input_tokens"] is None
        assert changed["costs"]["candidate_input_tokens"] == costs["candidate_input_tokens"]
        return
    database = (
        windows_path(root) / rows(root / "per_task.jsonl")[0]["report"]
    ).parent / "run.sqlite3"
    database.rename(database.with_suffix(".withheld"))
    checked = tool.export(root, **params)["inspection"]
    assert checked["scope"] == "not_ready" and checked["runs_without_ledger"] == 1


def test_decisions_are_bound_without_sharing_notes_or_packet_ids(
    archived: Archive, tmp_path: Path
) -> None:
    root, _ = archived
    path = tmp_path / "PRIVATE-human.jsonl"
    ids = [packet["review_id"] for packet in rows(root / "review_packets.jsonl")]
    decisions = [dict(review_id=k, success=i == 0, note="PRIVATE note") for i, k in enumerate(ids)]
    for bad in (
        decisions * 2,
        [dict(review_id="PRIVATE", success=True)],
        [{**decisions[0], "success": "false"}],
    ):
        save(path, bad)
        with pytest.raises(ValueError):
            tool.export(root, human=path)
    for count, status in ((0, "pending"), (1, "partial"), (len(ids), "complete")):
        save(path, decisions[:count])
        result = tool.export(root, human=path)
        stats = result["overall"]["blind_review"]
        assert stats["status"] == status and stats["reviewed"] == count
        assert stats["pending_packets"] == len(ids) - count
        assert stats["passed"] == stats["rule_disagreements"] == (1 if count else None)
        assert sum(r["human_success"] is not None for r in result["attempts"]) == count
        assert not any(k in json.dumps(result) for k in ["PRIVATE", *ids])


def test_verify_binds_source_not_just_anonymous_numbers(pair: Pair, tmp_path: Path) -> None:
    root, _ = pair
    target = tmp_path / "export.json"
    tool.main(["--archive", str(root), "--output", str(target)])
    before = read_record(target)
    path = root / "manifest.json"
    write_json(path, {**read_record(path), "model": "other-private-model"})
    assert tool.export(root)["archive_sha256"] != before["archive_sha256"]
    with pytest.raises(SystemExit):
        tool.main(["--archive", str(root), "--verify", str(target)])
    with pytest.raises(ValueError):
        tool.export(root, review=tmp_path / "missing")


@pytest.fixture
def lexical(pair: Pair) -> Path:
    root, _ = pair
    manifest = read_record(root / "manifest.json")
    del manifest["retriever"]
    manifest["dataset"].update(
        sha256=LEGACY_SHA256,
        version="qasper-v0.3-extractive-20-m9",
        split_counts={"dev": 0, "frozen": 20},
    )
    names = {key: f"qasper-{i:02d}" for i, key in enumerate(manifest["task_budgets"], 1)}
    manifest["task_budgets"] = {names[k]: v for k, v in manifest["task_budgets"].items()}
    write_json(root / "manifest.json", manifest)
    for file in ("per_task.jsonl", "retrieval.jsonl"):
        path = root / file
        records = rows(path)
        for record in records:
            record["task_id"] = names[record["task_id"]]
            if file != "retrieval.jsonl":
                continue
            del record["recall"]
            step = record["trace"]["searches"][0]
            step["candidate_ids"] += ["ev-" + str(i) * 16 for i in range(1, 6)]
            step["returned_ids"] = step["candidate_ids"][:5]
            record["target_ids"]["second"] = step["candidate_ids"][-1]
            record["ranks"]["second"] = [6]
            record["outcomes"]["second"] = "below_limit"
            record["counts"]["below_limit"] = 1
        save(path, records)
    return root


def test_observed_lexical_only_explicit_legacy_export(
    lexical: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(ValueError):
        Comparable.read(lexical)
    with pytest.raises(ValueError):
        tool.export(lexical)
    with pytest.raises(ValueError):
        tool.export(lexical, legacy_lexical=True, plan=tmp_path / "unknown")
    target = tmp_path / "summary.json"
    args = ["--archive", str(lexical), "--legacy-lexical"]
    tool.main([*args, "--output", str(target)])
    data = read_record(target)
    assert data["inspection"]["scope"] == "legacy"
    assert data["retrieval"] == "legacy_lexical_observed"
    assert data["legacy_observation"] == dict(
        method="lexical",
        profile_verified=False,
        recall_basis="observed_unique_targets",
        searches=8,
    )
    rates = data["attempts"][0]["ratios"]
    assert rates["candidate_recall"] == [2, 2] and rates["returned_recall"] == [1, 2]
    assert rates["returned_aspects"] is None
    assert data["overall"]["ratios"]["returned_recall"]["macro"] == 0.5
    tool.main([*args, "--verify", str(target)])
    raw = target.read_text(encoding="utf-8") + capsys.readouterr().out
    assert not any(word in raw for word in ("qasper-01", "baseline", "private", "ev-"))


def test_legacy_export_rejects_wrong_source_or_newer_archive(lexical: Path) -> None:
    path = lexical / "manifest.json"
    initial = read_record(path)
    for changes in (
        {"version": "phase7-v2"},
        {"retriever": None},
        {"retriever": {"mode": "baseline"}},
        {"passage_limit": 6},
        {"dataset": {**initial["dataset"], "version": "other"}},
        {"dataset": {**initial["dataset"], "sha256": dict.fromkeys(LEGACY_SHA256, "a" * 64)}},
    ):
        write_json(path, {**initial, **changes})
        with pytest.raises(ValueError):
            tool.export(lexical, legacy_lexical=True)
    write_json(path, initial)
    write_json(lexical / "batch.json", {})
    with pytest.raises(ValueError):
        tool.export(lexical, legacy_lexical=True)


def test_legacy_export_requires_every_search_and_coherent_targets(lexical: Path) -> None:
    path = lexical / "retrieval.jsonl"
    items = rows(path)
    first = items[0]
    trace = first["trace"]
    step = trace["searches"][0]
    invalid: list[Row] = [
        {"trace": None},
        {"corpus_matches": False},
        {"trace": {**trace, "complete_ranking": False}},
        {"trace": {**trace, "searches": []}},
        {"ranks": {**first["ranks"], "second": [5]}},
        {"target_ids": {}},
    ]
    mutations: tuple[Row, ...] = (
        dict(method="bm25"),
        dict(returned_ids=[]),
        dict(candidate_ids=[]),
        dict(candidate_ids=step["candidate_ids"] * 2),
        dict(candidate_ids=[], returned_ids=[], merged_ids=[]),
        dict(returned_ids=step["returned_ids"][::-1]),
        dict(limit=6),
    )
    for changes in mutations:
        invalid.append({"trace": {**trace, "searches": [{**step, **changes}]}})
    for replacement in ([], [first, first], *[[{**first, **change}] for change in invalid]):
        save(path, replacement + items[1:])
        with pytest.raises(ValueError):
            tool.export(lexical, legacy_lexical=True)
