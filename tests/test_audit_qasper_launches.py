"""Only temporary synthetic plans, launch records and mocked HTTP response contracts."""

import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from test_check_qasper_batch import frozen as frozen
from test_check_qasper_batch import labels as labels
from test_check_qasper_batch import respond
from test_check_qasper_batch import setup as setup
from test_phase2_live import output

from researchos.contracts import Strategy
from researchos.evaluation import quality
from researchos.evaluation.batch import (
    batch_fields,
    digest_json,
    preview,
    read_record,
    save_plan,
)
from researchos.evaluation.dataset import FrozenDataset, file_hash
from researchos.evaluation.formal import PlannedLaunch, receipt
from researchos.evaluation.launch import claim_launch
from researchos.evaluation.progress import Journal
from researchos.evaluation.quality import evaluate
from researchos.persistence.sqlite_paths import windows_path
from researchos.service import reserve_run_directory
from researchos.storage import write_json

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks"))
import audit_qasper_launches as tool  # noqa: E402
from check_qasper_batch import inspect_batch  # noqa: E402


def respond_all(request: httpx.Request) -> httpx.Response:
    payload = json.loads(json.loads(request.content)["messages"][1]["content"])
    if "search_allowed" not in payload:
        other: Callable[[httpx.Request], httpx.Response] = respond
        return other(request)
    reply: Callable[..., httpx.Response] = output
    if not payload["evidence"]:
        return reply({"query": {"terms": ["additional"], "match": "any"}})
    item = payload["evidence"][0]
    claim = dict(claim_id="x", kind="fact", text=item["text"], evidence_ids=[item["evidence_id"]])
    return reply({"evidence_sufficient": True, "draft": {"summary_claims": [claim]}})


@dataclass
class Suite:
    plan: Path
    data: FrozenDataset
    settings: dict[str, Any]
    saved: dict[str, Any]
    labels: Path
    out: Path

    def start(self, path: Path, previous: str | None = None) -> Journal:
        PlannedLaunch(self.plan, retry_after=previous, labels=self.labels).record(
            self.data, self.saved, path
        )
        save_plan(path / "batch.json", self.saved)
        return Journal(path, self.saved)

    def finish(self, path: Path, previous: str | None = None) -> str:
        launch = PlannedLaunch(self.plan, retry_after=previous, labels=self.labels)
        with httpx.Client(transport=httpx.MockTransport(respond_all)) as client:
            evaluate(
                path,
                self.data,
                self.data.tasks,
                self.saved["strategies"],
                mode="live",
                client=client,
                launch=launch,
                **self.settings,
            )
        return str(read_record(path / "launch.json")["launch_id"])


@pytest.fixture
def suite(setup: tuple[Any, ...], tmp_path: Path) -> Suite:
    return prepare(setup, tmp_path, ("A1", "F"), 1)


def prepare(
    setup: tuple[Any, ...], tmp_path: Path, strategies: tuple[Strategy, ...], repeats: int
) -> Suite:
    data, options, _, review, _ = setup
    options["judge"] = True
    options["repeats"] = repeats
    root = windows_path(tmp_path)
    plan, proof = root / "PRIVATE.json", root / "PRIVATE-proof.json"
    saved = preview(data, data.tasks, strategies, **options)
    save_plan(plan, saved)
    save_plan(proof, receipt(inspect_batch(data.root, "PRIVATE-reviewer", plan, review=review)))
    return Suite(plan, data, options, saved, proof, root / "PRIVATE-dir")


def test_production_order_and_shared_prefix_in_two_repeats(
    setup: tuple[Any, ...], tmp_path: Path
) -> None:
    suite = prepare(setup, tmp_path, ("A1", "B1", "F"), 2)
    path = suite.out / "batch"
    suite.finish(path)
    rows = [json.loads(line) for line in (path / "per_task.jsonl").read_bytes().splitlines()]
    assert [(r["task_id"], r["repeat"], r["strategy"]) for r in rows] == [
        (task.id, n, s) for task in suite.data.tasks for n in (1, 2) for s in ("F", "A1", "B1")
    ]
    for full, branch in zip(rows[::3], rows[1::3], strict=True):
        assert Path(full["report"]).parent.name == branch["shared_from"]
    report = tool.inventory(suite.plan, [suite.out])
    assert report["request_counts_complete"] and report["accounting_complete"], report["launches"][
        0
    ]
    assert not report["billing_verified"] and report["unknown_usage"] == 0
    counts = report["totals"]
    assert counts["shared_prefix_requests"] == 12
    assert counts["judge_requests"] == sum(r["semantic_calls"] for r in rows) > 0
    assert counts["total_model_requests"] == sum(
        r["usage"]["model_calls"] + r["semantic_calls"] for r in rows
    )


def test_gaps_keep_request_counts_but_never_certify_usage_and_links_are_rejected(
    suite: Suite,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder = suite.out / "usage"
    suite.finish(folder)
    path = folder / "per_task.jsonl"
    original = path.read_bytes()
    meta = folder / "manifest.json"
    manifest = read_record(meta)
    for missing in (1, None):
        rows = [json.loads(line) for line in original.splitlines()]
        if missing:
            rows[0]["usage"]["model_calls_without_usage"] = missing
        else:
            del rows[0]["usage"]["model_calls_without_usage"]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
        write_json(meta, {**manifest, **batch_fields(folder, suite.saved)})
        report = tool.inventory(suite.plan, [suite.out])
        assert report["launches"][0]["model_calls_without_usage"] == missing
        assert report["totals"]["candidate_requests"] == 14
        assert report["request_counts_complete"] and not report["accounting_complete"]
        assert report["unknown_usage"] == 1 and not report["billing_verified"]
    path.write_bytes(original)
    write_json(meta, manifest)
    trace = next((folder / "judge-traces").glob("*.jsonl"))
    records = [json.loads(line) for line in trace.read_bytes().splitlines()]
    call = next(e for e in records if e["event_type"] == "model_finished")
    del call["usage"]["input_tokens"]
    trace.write_text("".join(json.dumps(e) + "\n" for e in records), encoding="utf8")
    report = tool.inventory(suite.plan, [suite.out])
    assert report["launches"][0]["judge_calls_without_usage"] == 1
    assert report["unknown_usage"] == 1 and not report["accounting_complete"]
    trace.rename(trace.with_suffix(".withheld"))
    report = tool.inventory(suite.plan, [suite.out])
    assert report["launches"][0]["judge_calls_without_usage"] is None
    assert report["unknown_usage"] == 1 and report["request_counts_complete"]
    # The Windows sandbox does not support creating hard links.
    original_stat = Path.lstat

    def linked(p: Path) -> os.stat_result:
        info = original_stat(p)
        if p.name == "per_task.jsonl":
            return os.stat_result((*info[:3], 2, *info[4:]))
        return info

    monkeypatch.setattr(Path, "lstat", linked)
    report = tool.inventory(suite.plan, [suite.out])
    assert report["launches"][0]["state"] == "conflict" and not report["request_counts_complete"]


def test_count_both_stages_once_across_roots_and_detect_truncation(
    suite: Suite, capsys: pytest.CaptureFixture[str]
) -> None:
    out, other = suite.out, suite.out.with_name("OTHER")
    args = ["--plan", str(suite.plan), "--out-dir", str(out)]
    assert tool.main(args) == 1
    initial = json.loads(capsys.readouterr().out)
    assert not out.exists() and initial["attempts"] == 0
    assert initial["totals"]["total_model_requests"] is None
    one = suite.finish(out / "one")
    two = suite.finish(other / "two", one)
    before = {p: file_hash(p) for p in out.rglob("*") if p.is_file()}
    assert tool.main([*args, "--out-dir", str(other), "--out-dir", str(out)]) == 0
    raw = capsys.readouterr().out
    assert all(v not in raw for v in ("PRIVATE", "deepseek", "0000.000", "http", "ev-", "question"))
    report = json.loads(raw)
    assert report["attempts"] == 2 and report["new_model_requests"] == 0
    assert [r["launch_id"] for r in report["launches"]] == [one, two]
    assert [r["retry_after"] for r in report["launches"]] == [None, one]
    assert report["accounting_complete"]
    totals = report["totals"]
    assert totals["candidate_requests"] == 28 and totals["shared_prefix_requests"] == 12
    assert totals["judge_requests"] > 0
    assert totals["total_model_requests"] == 28 + totals["judge_requests"]
    assert before == {p: file_hash(p) for p in out.rglob("*") if p.is_file()}
    partial = tool.inventory(suite.plan, [out])
    assert partial["launches"][1]["state"] == "missing"
    assert partial["totals"]["candidate_requests"] is None
    (tail,) = suite.plan.parent.glob(".researchos-launch-*/00000002.json")
    tail.rename(suite.plan.parent / "removed-tail")
    truncated = tool.inventory(suite.plan, [out, other])
    assert truncated["unlinked_archives"] == 1 and not truncated["accounting_complete"]
    assert all(v is None for v in truncated["totals"].values())


def test_missing_claim_and_interrupted_generation_or_judge_are_never_zero(suite: Suite) -> None:
    first = claim_launch(suite.plan, suite.saved["batch_sha256"])
    second = suite.start(suite.out / "second", first)
    second.start("F")
    second.finish(False, dict(model_calls=4, shared_model_calls=0))
    second.start("A1")
    previous = read_record(suite.out / "second" / "launch.json")["launch_id"]
    third = suite.start(suite.out / "third", previous)
    for strategy in ("F", "A1", "F", "A1"):
        third.start(strategy)
        third.finish(False, dict(model_calls=2, shared_model_calls=0 if strategy == "F" else 1))
    third.score(0, 1)
    third.score(1)
    report = tool.inventory(suite.plan, [suite.out])
    missing, generating, grading = report["launches"]
    assert report["unknown_usage"] == 3 and not report["accounting_complete"]
    assert missing["state"] == "missing" and missing["known_candidate_requests"] is None
    assert generating["state"] == "unfinished" and generating["generation_unconfirmed"] == 1
    assert generating["known_candidate_requests"] == 4
    assert grading["score_unconfirmed"] == 1 and grading["known_judge_requests"] == 1
    assert grading["known_candidate_requests"] == 8 and grading["known_shared_prefix_requests"] == 2
    assert all(r["total_model_requests"] is None for r in report["launches"])
    assert all(v is None for v in report["totals"].values())


def test_conflicts_and_orphans_are_local_and_not_counted(suite: Suite) -> None:
    folder = suite.out / "missing-progress"
    suite.start(folder)
    (folder / "progress.json").unlink()
    launch = folder / "launch.json"
    before = read_record(launch)
    other = suite.out / "other"
    suite.start(other, before["launch_id"])
    assert tool.inventory(suite.plan, [suite.out])["launches"][0]["state"] == "incomplete"
    for changes in (
        {"retry_after": before["launch_id"]},
        {"batch_sha256": "b" * 64},
        {"label_receipt": None},
        {"label_receipt": {**before["label_receipt"], "confirmed": 1}},
    ):
        write_json(launch, {**before, **changes})
        first, second = tool.inventory(suite.plan, [suite.out])["launches"]
        assert first["state"] == "conflict" and second["state"] == "unfinished"
    write_json(launch, before)
    save_plan(suite.out / "duplicate" / "launch.json", before)
    report = tool.inventory(suite.plan, [suite.out])
    assert report["launches"][0]["state"] == "conflict"
    launch.write_bytes(b"{")
    assert tool.inventory(suite.plan, [suite.out])["unlinked_archives"] == 1


def test_resealed_progress_cannot_shift_calls_between_tasks(suite: Suite) -> None:
    folder = suite.out / "export"
    suite.finish(folder)
    progress = folder / "progress.json"
    saved = read_record(progress)
    saved.pop("snapshot_sha256")
    saved["steps"][0]["model_calls"] += 1
    saved["steps"][1]["model_calls"] -= 1
    write_json(progress, {**saved, "snapshot_sha256": digest_json(saved)})
    meta = folder / "manifest.json"
    write_json(meta, {**read_record(meta), **batch_fields(folder, suite.saved)})
    report = tool.inventory(suite.plan, [suite.out])
    assert report["launches"][0]["state"] == "conflict"
    assert report["totals"]["total_model_requests"] is None


def test_repeated_run_ids_block_charging_both_launches(
    suite: Suite, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = str(uuid4())

    def reserve(parent: Path) -> Path:
        if parent.parent.name == "F" and parent.parent.parent.name == suite.data.tasks[0].id:
            path = parent / shared
            path.mkdir(parents=True)
            return path
        return reserve_run_directory(parent)

    monkeypatch.setattr(quality, "reserve_run_directory", reserve)
    one = suite.finish(suite.out / "first")
    suite.finish(suite.out / "second", one)
    result = tool.inventory(suite.plan, [suite.out])
    assert [row["state"] for row in result["launches"]] == ["conflict", "conflict"]
    assert all(v is None for v in result["totals"].values())
    assert not result["accounting_complete"] and shared not in json.dumps(result)


def test_damaged_plan_or_chain_stops_without_printing_inputs(
    suite: Suite, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["--plan", str(suite.plan), "--out-dir", str(suite.out)]
    suite.start(suite.out / "partial")
    (claim,) = suite.plan.parent.glob(".researchos-launch-*/00000001.json")
    for path in (suite.plan, claim):
        saved = path.read_bytes()
        path.write_text("PRIVATE", encoding="utf8")
        with pytest.raises(SystemExit, match="2"):
            tool.main(args)
        captured = capsys.readouterr()
        assert not captured.out and "PRIVATE" not in captured.err
        path.write_bytes(saved)
