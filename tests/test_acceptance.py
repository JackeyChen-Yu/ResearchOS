"""Contract tests of the exporter. No papers, providers or evaluation runs."""

import csv
import json
from pathlib import Path

import pytest

from researchos.cli import main
from researchos.evaluation.dataset import (
    Aspect,
    Corpus,
    DatasetManifest,
    FrozenDataset,
    Label,
    PublicTask,
)
from researchos.evaluation.judge import HumanReview
from researchos.evaluation.quality import Attempt, export_quality, review_existing, score
from researchos.evaluation.recall import trace_recall
from researchos.evaluation.scoring import ReviewPacket
from researchos.retrieval import RetrievalTrace, SearchStep
from researchos.storage import write_json, write_jsonl
from researchos.tools.local import Fixture


def read_csv(directory: Path) -> list[dict[str, str]]:
    with (directory / "acceptance.csv").open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


@pytest.fixture
def archive(tmp_path):
    output = tmp_path / "private-source"
    output.mkdir()
    dataset = FrozenDataset(
        output, DatasetManifest(version="unit-v1", sha256={}, split_counts={}), (), {}
    )
    task = PublicTask(
        id="t01",
        topic_group="test",
        split="dev",
        category="comparison",
        question="private-question",
        corpus_id="unit",
    )
    label = Label(
        id=task.id,
        status="draft",
        aspects=(Aspect(id="private-tag", patterns=("x",), source_groups=(("a", "b"),)),),
    )
    failed, packet = score(
        Attempt(task, "A1", 1, None, 1.25, "TimeoutError"),
        dataset,
        label,
        output,
        {task.id},
        1,
        judge=False,
    )
    assert packet is None
    usage = dict(
        local_tool_calls=0,
        shared_local_tool_calls=1,
        model_calls=1,
        shared_model_calls=3,
        input_tokens=30,
        output_tokens=10,
        api_key="private-token",
    )
    ids = {"a": "ev-" + "a" * 16, "b": "ev-" + "b" * 16}
    step = SearchStep(
        method="rrf",
        candidate_ids=tuple(ids.values()),
        returned_ids=(ids["a"],),
        limit=1,
        round=1,
        task=1,
        supplement=False,
        shared=True,
        duration_ms=2,
        merged_ids=(ids["a"],),
    )
    trace = RetrievalTrace(searches=(step,), complete_ranking=True)
    diagnostic = failed.diagnostic.model_copy(
        update=dict(
            repeat=2,
            corpus_matches=True,
            stop_reason="evidence_sufficient",
            trace=trace,
            usage=usage,
            retrieved=("private-tag",),
            target_ids=ids,
            ranks={"a": (1,), "b": (2,)},
            outcomes={"a": "published", "b": "below_limit"},
            counts={"published": 1, "below_limit": 1},
            recall=trace_recall(label, ids, trace),
        )
    )
    packet = ReviewPacket(review_id="blind-71", question=task.question, claims=(), evidence=())
    passed = failed.model_copy(
        update=dict(
            repeat=2,
            success=True,
            normalized_success=True,
            failures=(),
            matched=("private-tag",),
            normalized_matched=("private-tag",),
            retrieved=("private-tag",),
            usage=usage,
            diagnostic=diagnostic,
            citation_valid=3,
            citation_total=3,
            stop_reason=diagnostic.stop_reason,
            review_id=packet.review_id,
            report="private/report.json",
            trace="private/events.jsonl",
            semantic_error="private-error",
        )
    )
    export_quality(
        output,
        dataset,
        (failed, passed),
        (packet,),
        suite="dev",
        mode="live",
        seed=1,
        repeats=2,
        strategies=("A1",),
        human=(),
        model="unit-model",
        task_budgets={},
        retrieval="rrf",
    )
    return output


def test_acceptance_keeps_failures_and_separates_shared_usage(archive):
    failed, passed = read_csv(archive)
    assert failed["success"] == "false" and failed["failure"] == "状态错误"
    assert failed["category"] == passed["category"] == "comparison"
    assert failed["label_status"] == passed["label_status"] == "draft"
    assert failed["human_sampled"] == "true" and failed["packet_available"] == "false"
    assert failed["targets"] == failed["citation_total"] == failed["model_calls"] == "N/A"
    assert passed["task_id"] == "t01" and passed["strategy"] == "A1" and passed["repeat"] == "2"
    assert passed["model"] == "unit-model" and passed["retrieval"] == "rrf"
    assert passed["dataset"] == "unit-v1" and passed["elapsed_seconds"] == "1.25"
    assert passed["candidate_hits"] == passed["targets"] == "2"
    assert passed["returned_hits"] == "1" and passed["recall_at_k"] == "0.5"
    assert passed["covered"] == passed["required_aspects"] == passed["matched"] == "1"
    assert passed["citation_valid"] == passed["citation_total"] == "3"
    assert passed["model_calls"] == "1" and passed["shared_model_calls"] == "3"
    assert passed["local_tool_calls"] == "0" and passed["shared_local_tool_calls"] == "1"
    assert passed["shared_model_calls_without_usage"] == "N/A"
    assert passed["input_tokens"] == "30" and passed["output_tokens"] == "10"
    assert passed["human_reviewed"] == "false" and passed["human_success"] == "N/A"
    assert passed["packet_available"] == passed["human_sampled"] == "true"
    csv_text = (archive / "acceptance.csv").read_text(encoding="utf-8")
    assert all(key not in csv_text for key in ("private", "blind-71", "review_id", "ev-"))


def test_review_existing_joins_by_attempt_without_mutating_source(
    archive, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr("researchos.evaluation.cli.load_settings", lambda: pytest.fail("settings"))
    manual = tmp_path / "manual.jsonl"
    write_jsonl(manual, (HumanReview(review_id="blind-71", success=False, note="private-note"),))
    original = (archive / "acceptance.csv").read_bytes()
    diagnostic = archive / "retrieval.jsonl"
    diagnostic.write_bytes(diagnostic.read_bytes().splitlines()[-1] + b"\n")
    args = ["--review-existing", str(archive), "--human-reviews", str(manual)]
    check = tmp_path / "verify-only"
    assert main(["eval", *args, "--dry-run", "--out-dir", str(check)]) == 0
    assert json.loads(capsys.readouterr().out)["reviewed"] == 1
    assert not check.exists()
    assert main(["eval", *args, "--out-dir", str(tmp_path)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["rule_disagreements"] == summary["reviewed"] == 1
    assert summary["real_model_calls"] == 0 and summary["acceptance"] == "acceptance.csv"
    output = Path(summary["output"])
    assert output != archive and (archive / "acceptance.csv").read_bytes() == original
    failed, passed = read_csv(output)
    assert failed["targets"] == failed["human_success"] == "N/A"
    assert passed["human_reviewed"] == "true" and passed["human_success"] == "false"
    assert passed["recall_at_k"] == "0.5" and passed["retrieval"] == "rrf"
    assert "private" not in str(passed) and "blind-71" not in str(passed)


def test_legacy_archive_never_exports_free_text_or_invents_unknowns(archive, tmp_path):
    manual = tmp_path / "manual.jsonl"
    manual.write_bytes(b"")
    write_json(
        archive / "manifest.json",
        {
            "mode": "live",
            "model": "sk-abcdefghijklmno",
            "dataset": {"provenance": "published_papers", "version": "=private"},
        },
    )
    (archive / "retrieval.jsonl").unlink()
    tasks = archive / "per_task.jsonl"
    raw = [json.loads(line) for line in tasks.read_bytes().splitlines()]
    for row in raw:
        del row["review_sampled"], row["normalized_success"]
        row["stop_reason"] = "/tmp/private"
    raw[0]["failures"].append("+private")
    raw[1]["usage"].update(model_calls_without_usage=1, local_tool_calls="private")
    tasks.write_text("".join(json.dumps(row) + "\n" for row in raw), encoding="utf-8")
    summary = review_existing(archive, manual, out_dir=tmp_path)
    failed, passed = read_csv(Path(summary["output"]))
    assert failed["human_sampled"] == "N/A" and passed["human_sampled"] == "true"
    assert failed["failure"] == "状态错误|other"
    assert passed["input_tokens"] == passed["output_tokens"] == passed["local_tool_calls"] == "N/A"
    assert passed["dataset"] == passed["model"] == passed["retrieval"] == "N/A"
    assert passed["targets"] == passed["normalized_success"] == passed["stop_reason"] == "N/A"


def test_duplicate_packet_cannot_change_review_assignment(archive, tmp_path):
    packets = archive / "review_packets.jsonl"
    packets.write_bytes(packets.read_bytes() * 2)
    manual = tmp_path / "manual.jsonl"
    write_jsonl(manual, (HumanReview(review_id="blind-71", success=True),))
    with pytest.raises(ValueError, match="一一对应"):
        review_existing(archive, manual, out_dir=tmp_path)
    assert not list(tmp_path.glob("human-review-*"))


@pytest.mark.parametrize("defect", ["duplicate", "incomplete", "different-run"])
def test_archive_ambiguous_diagnostic_does_not_imply_miss(archive, tmp_path, defect):
    diagnostics = archive / "retrieval.jsonl"
    recorded = json.loads(diagnostics.read_bytes().splitlines()[-1])
    if defect == "duplicate":
        diagnostics.write_bytes(diagnostics.read_bytes() * 2)
    else:
        if defect == "incomplete":
            recorded["trace"]["complete_ranking"] = False
        else:
            recorded["elapsed_seconds"] += 1
        diagnostics.write_text(json.dumps(recorded) + "\n", encoding="utf-8")
    manual = tmp_path / "manual.jsonl"
    write_jsonl(manual, (HumanReview(review_id="blind-71", success=True),))
    summary = review_existing(archive, manual, out_dir=tmp_path)
    _, passed = read_csv(Path(summary["output"]))
    assert passed["human_success"] == "true" and passed["citation_valid"] == "3"
    assert passed["targets"] == passed["recall_at_k"] == passed["covered"] == "N/A"


@pytest.mark.parametrize(
    "defect",
    [
        "missing_targets",
        "stale_counts",
        "ratio",
        "aspect",
        "missing_aspect",
        "stale_rank",
        "wrong_return",
        "shared_search",
        "wrong_method",
        "usage_type",
    ],
)
def test_archive_rejects_impossible_recall_but_preserves_independent_counts(
    archive, tmp_path, defect
):
    diagnostics = archive / "retrieval.jsonl"
    recorded = json.loads(diagnostics.read_bytes().splitlines()[-1])
    step = recorded["trace"]["searches"][0]
    if defect == "missing_targets":
        recorded["target_ids"] = {}
    elif defect == "stale_counts":
        recorded["recall"].update(returned_hits=2, recall_at_k=1)
    elif defect == "ratio":
        recorded["recall"]["candidate_recall"] = 0.5
    elif defect == "aspect":
        recorded["recall"].update(covered=2, aspect_coverage=2)
    elif defect == "missing_aspect":
        recorded["recall"].update(covered=0, aspect_coverage=0)
    elif defect == "stale_rank":
        recorded["ranks"]["a"] = [2]
    elif defect == "wrong_return":
        step["returned_ids"] = step["candidate_ids"][1:]
    elif defect == "shared_search":
        step["shared"] = False
    elif defect == "wrong_method":
        step["method"] = "lexical"
    else:
        recorded["usage"]["model_calls"] = True  # True == 1 is not a type-safe join.
    diagnostics.write_text(json.dumps(recorded) + "\n", encoding="utf-8")
    manual = tmp_path / "manual.jsonl"
    manual.write_bytes(b"")
    summary = review_existing(archive, manual, out_dir=tmp_path)
    _, passed = read_csv(Path(summary["output"]))
    for key in ("targets", "candidate_hits", "returned_hits", "recall_at_k", "covered"):
        assert passed[key] == "N/A"
    assert passed["success"] == "true" and passed["citation_total"] == "3"
    assert passed["shared_model_calls"] == "3"


def test_supplement_counts_attempts_not_tasks_or_rounds(tmp_path):
    from researchos.evaluation.quality import Result

    dataset = FrozenDataset(
        tmp_path, DatasetManifest(version="unit", sha256={}, split_counts={}), (), {}
    )
    rows = [
        Result(
            task_id="one",
            category="fact_check",
            strategy="F",
            repeat=i,
            label_status="draft",
            success=False,
            failures=("必答点缺失或引用不支撑",),
            abstention_expected=False,
            required=1,
            proposed=2 if i < 4 else 0,
            executed=2 if i < 4 else 0,
            retrieved=("x",) if i < 3 else (),
            elapsed_seconds=1,
            usage={},
        )
        for i in range(1, 5)
    ]
    export_quality(
        tmp_path,
        dataset,
        rows,
        (),
        suite="dev",
        mode="live",
        seed=1,
        repeats=4,
        strategies=("F",),
        human=(),
        model="unit",
        task_budgets={},
    )
    text = (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert "同题重复分别统计" in text
    assert "| 6/6 | 2/3 |" in text
    with (tmp_path / "metrics.csv").open(encoding="utf-8") as stream:
        gain = next(r for r in csv.DictReader(stream) if r["name"] == "Supplement Evidence Gain")
    assert (gain["numerator"], gain["denominator"]) == ("2", "3")


def test_dry_run_token_budget_counts_candidate_attempts_only(tmp_path, monkeypatch, capsys):
    task = PublicTask(
        id="t01",
        topic_group="test",
        split="frozen",
        category="comparison",
        question="private",
        corpus_id="unit",
        max_tokens=3000,
        max_rounds=1,
    )
    second = task.model_copy(update={"id": "t02", "max_tokens": 4500, "max_rounds": 2})
    dataset = FrozenDataset(
        tmp_path,
        DatasetManifest(version="unit-v1", sha256={}, split_counts={}),
        (task, second, task.model_copy(update={"id": "t03", "split": "dev", "max_rounds": 3})),
        {"unit": Corpus(id="unit", documents=(Fixture(id="a", title="T", text="x", tags=()),))},
    )
    monkeypatch.setattr(FrozenDataset, "load", lambda _: dataset)
    monkeypatch.setattr("researchos.evaluation.cli.load_settings", lambda: pytest.fail("settings"))
    args = ["--strategy", "F", "--strategy", "A1", "--repeat", "3", "--judge"]
    assert main(["eval", "--dataset", str(tmp_path), "--dry-run", *args]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["tasks"] == 2 and plan["attempts"] == 12 and plan["max_judge_requests"] > 0
    assert plan["max_estimated_tokens"] == (3000 + 4500) * 2 * 3
    assert plan["estimated_token_scope"] == "candidate_only"
    assert plan["max_judge_estimated_tokens"] is plan["max_total_estimated_tokens"] is None
    assert plan["max_rounds_per_attempt"] == 2
