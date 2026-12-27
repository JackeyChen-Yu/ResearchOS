"""Synthetic holdout files and isolated HTTP contract fixtures. No research results."""

import csv
import json
from functools import partial
from uuid import uuid4

import httpx
import pytest
from test_phase2_live import output, planned_task, settings
from test_qasper_labels import frozen as frozen
from test_qasper_labels import labels as labels
from test_qasper_labels import review as label_review

from researchos.evaluation import batch, quality
from researchos.evaluation.batch import (
    REPORT_FILES,
    batch_fields,
    check_plan,
    digest_json,
    preview,
    read_plan,
    read_record,
    save_plan,
)
from researchos.evaluation.dataset import FrozenDataset, file_hash
from researchos.evaluation.progress import batch_status
from researchos.evaluation.quality import Result, evaluate, load_review_archive
from researchos.evaluation.recover import recover_archive
from researchos.retrieval import RetrievalTrace
from researchos.storage import write_json


@pytest.fixture
def tool(labels):
    import check_qasper_batch

    return check_qasper_batch


@pytest.fixture
def setup(frozen, labels, tmp_path):
    data = FrozenDataset.load(frozen)
    options = dict(
        suite="frozen", seed=2026, repeats=1, retrieval="baseline", judge=False, settings=settings()
    )
    plan = preview(data, data.tasks, ("A1", "F"), **options)
    path = tmp_path / "PRIVATE-plan.json"
    save_plan(path, plan)
    result = tmp_path / "PRIVATE-review.json"
    write_json(result, label_review(labels.prepare(frozen, "PRIVATE-reviewer")))
    args = ["--dataset", str(frozen), "--reviewer", "PRIVATE-reviewer", "--plan", str(path)]
    return data, options, path, result, args


def test_review_is_independent_and_pending_by_default(tool, setup, capsys):
    data, _, plan, review, args = setup
    before = {p: file_hash(p) for p in data.root.iterdir()}
    assert tool.main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["pending"] == 2 and not result["ready"] and result["status"] == "pending"
    assert result["confirmed"] == result["inspection_model_requests"] == 0
    assert (
        "review_sha256" not in result and result["batch_sha256"] == read_plan(plan)["batch_sha256"]
    )
    assert result["max_total_model_requests"] == 36 and result["published_holdout"]
    assert result["paper_group_count"] == 2
    args += ["--review", str(review)]
    for decision, code in (("pending", 1), ("issue", 1), ("confirmed", 0)):
        doc = json.loads(review.read_bytes())
        doc["rows"][0]["decision"] = decision
        write_json(review, doc)
        assert tool.main(args) == code
        out = capsys.readouterr()
        assert not out.err and "PRIVATE" not in out.out and "0000.000" not in out.out
        result = json.loads(out.out)
        assert result["ready"] == (code == 0) and result["review_sha256"] == file_hash(review)
        assert result["issues"] == int(decision == "issue")
        assert not any(
            result[k]
            for k in (
                "identity_verified",
                "authorization_verified",
                "chronology_verified",
                "archive_checked",
            )
        )
    assert before == {p: file_hash(p) for p in data.root.iterdir()}


def test_only_archived_plans_can_omit_paper_groups_and_resealed_mismatch_is_rejected(tool, setup):
    data, _, path, *_ = setup
    plan = read_plan(path)
    assert plan["paper_groups"] == [1, 2]
    del plan["paper_groups"], plan["report_files"], plan["batch_sha256"]
    old = {**plan, "batch_sha256": digest_json(plan)}
    assert tool.validate_plan(data, old, archived=True) == "baseline"
    with pytest.raises(ValueError):
        tool.validate_plan(data, old)
    plan["paper_groups"] = [1, 1]
    changed = {**plan, "batch_sha256": digest_json(plan)}
    with pytest.raises(ValueError):
        tool.validate_plan(data, changed, archived=True)


def test_resealed_partial_or_mismatched_plans_are_rejected_before_review(tool, setup, capsys):
    data, options, path, review, args = setup
    plan = read_plan(path)
    for changed in (
        preview(data, data.tasks[:1], ("A1", "F"), **options),
        preview(data, data.tasks[::-1], ("A1", "F"), **options),
        {**plan, "task_budgets_sha256": "0" * 64},
        {**plan, "dataset_sha256": "1" * 64},
        {**plan, "paper_groups": [1, 1]},
        {**plan, "max_estimated_tokens": 4},
        {**plan, "max_local_searches": 4},
        {**plan, "model_sha256": "f" * 64},
        {**plan, "endpoint_sha256": None},
        {**plan, "prompt_version": "PRIVATE"},
        {**plan, "scoring_version": "PRIVATE"},
    ):
        changed.pop("batch_sha256")
        write_json(path, {**changed, "batch_sha256": digest_json(changed)})
        with pytest.raises(SystemExit) as exc:
            tool.main(args)
        assert exc.value.code == 2
        out = capsys.readouterr()
        assert not out.out and "PRIVATE" not in out.err and str(data.root) not in out.err
    write_json(path, plan)
    with pytest.raises(SystemExit):
        tool.main([*args, "--reviewer", "wrong", "--review", str(review)])
    with (data.root / "alignment.json").open("ab") as stream:
        stream.write(b"\n")
    with pytest.raises(SystemExit):
        tool.main(args)


def respond(request):
    system, user = json.loads(request.content)["messages"]
    role = system["content"].split("的 ")[1].split("。")[0]
    data = json.loads(user["content"])
    if role == "planner":
        return output({"version": 1, "tasks": [planned_task("example", "search_arxiv")]})
    if role == "researcher":
        reply = output(call="search_arxiv").json()
        call = reply["choices"][0]["message"]["tool_calls"][0]
        call["function"]["arguments"] = json.dumps({"query": "additional"})
        return httpx.Response(200, json=reply)
    if role == "critic":
        return output(
            {
                "task_id": "check",
                "verdict": "supported",
                "support_ids": [data["evidence"][0]["evidence_id"]],
                "stop_recommendation": True,
                "summary": "test",
            }
        )
    if role == "writer":
        ref = data["evidence"][0]
        return output(
            {
                "summary_claims": [
                    {
                        "claim_id": "x",
                        "kind": "fact",
                        "text": ref["text"],
                        "evidence_ids": [ref["evidence_id"]],
                    }
                ]
            }
        )
    if role == "grader":
        return output(
            {
                "pairs": [
                    {
                        "claim_id": "x",
                        "evidence_id": data["evidence"][0]["evidence_id"],
                        "verdict": "supported",
                    }
                ]
            }
        )
    assert role == "verify"
    return output({"items": [{"claim_id": "x", "verdict": "supported", "reason": "fixture"}]})


@pytest.mark.parametrize("legacy", [False, True])
def test_unknown_verification_retains_recall_and_attempt_but_not_a_v4_answer(
    setup, tmp_path, monkeypatch, legacy
):
    data, options, *_ = setup
    root = tmp_path / "timeouts"

    def timeout(request):
        if "的 verify。" in json.loads(request.content)["messages"][0]["content"]:
            raise httpx.ReadTimeout("unknown", request=request)
        return respond(request)

    with (
        monkeypatch.context() as patch,
        httpx.Client(transport=httpx.MockTransport(timeout)) as client,
    ):
        if legacy:
            # Produce the old temporary fixture using the frozen historical scoring rule.
            patch.setattr(batch, "SCORING_VERSION", "phase11-v3")
            patch.setattr(quality, "score", partial(quality.score, scoring_version="phase11-v3"))
        else:
            options["judge"] = True
            patch.setattr(quality, "judge_packet", lambda *_: pytest.fail("no answer to judge"))
        assert evaluate(
            root, data, data.tasks, ("A1", "F"), mode="live", client=client, **options
        ) == (4, 0)
    meta, rows, packets = load_review_archive(root)
    assert meta["scoring_version"] == ("phase11-v3" if legacy else "phase11-v4")
    assert len(packets) == len(rows) == 4
    assert all(bool(p.claims) == legacy and not p.evidence for p in packets)
    assert all(row.stop_reason == "verify_unconfirmed" for row in rows)
    assert all(row.answer_available == legacy and not row.writer_failed for row in rows)
    assert all(not row.normalized_success and not row.abstained for row in rows)
    assert all(row.usage["unknown_operations"] == 1 and not row.semantic_calls for row in rows)
    assert any(row.retrieved == ("span-2",) for row in rows)
    metrics = {m.name: m for m in quality.aggregate("F", [r for r in rows if r.strategy == "F"])}
    assert metrics["Model Answer Unavailable Runs"].value == (0 if legacy else 2)
    assert metrics["Task Success Rate"].denominator == 2
    with (root / "acceptance.csv").open(encoding="utf-8-sig", newline="") as stream:
        records = list(csv.DictReader(stream))
    assert len(records) == 4 and any(r["returned_hits"] == "1" for r in records)
    assert all(r["citation_total"] == ("0" if legacy else "N/A") for r in records)
    if not legacy:
        assert all(r["failure"] == "主张核验请求未确认" for r in records)
    assert ("phase11-v4" in (root / "summary.md").read_text(encoding="utf-8")) != legacy
    (root / "manifest.json").unlink()
    assert recover_archive(root, data.root, dry_run=True)["missing_before_export"] == 1


def test_v3_can_only_be_replayed_under_its_original_version(tool, setup, tmp_path, monkeypatch):
    data, options, current, review, _ = setup
    root = tmp_path / "old"
    with (
        monkeypatch.context() as patch,
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
    ):
        patch.setattr(batch, "SCORING_VERSION", "phase11-v3")
        patch.setattr(quality, "score", partial(quality.score, scoring_version="phase11-v3"))
        evaluate(root, data, data.tasks, ("A1", "F"), mode="live", client=client, **options)
    old_path = root / "batch.json"
    old = read_plan(old_path)
    assert old["scoring_version"] == "phase11-v3"
    with pytest.raises(ValueError, match="重新预览"):
        check_plan(old_path, read_plan(current))
    with pytest.raises(ValueError, match="版本"):
        tool.validate_plan(data, old)
    audit = tool.inspect_batch(data.root, "PRIVATE-reviewer", old_path, review=review, archive=root)
    assert audit["archive_checked"] and audit["scoring_version"] == "phase11-v3"
    assert audit["report_replay_status"] == "matched"
    with pytest.raises(ValueError):
        tool.inspect_batch(data.root, "PRIVATE-reviewer", current, review=review, archive=root)
    # Dropping v3's mandatory expanded budget fields must still fail even if rehashed.
    for key in (*batch.token_limits(old["max_estimated_tokens"], False), "batch_sha256"):
        if key != "max_estimated_tokens":
            old.pop(key)
    stripped = tmp_path / "stripped.json"
    write_json(stripped, {**old, "batch_sha256": digest_json(old)})
    with pytest.raises(ValueError):
        read_plan(stripped)


def test_duplicate_uuid_stops_before_dispatching_second_repetition(setup, tmp_path, monkeypatch):
    data, options, *_ = setup
    options["repeats"] = 2
    repeated = str(uuid4())
    calls = []

    def reserve(parent):
        path = parent / repeated
        path.mkdir(parents=True)
        return path

    def record(request):
        calls.append(request)
        return respond(request)

    monkeypatch.setattr(quality, "reserve_run_directory", reserve)
    with httpx.Client(transport=httpx.MockTransport(record)) as client:
        with pytest.raises(ValueError, match="UUID 重复"):
            evaluate(
                tmp_path / "repeat",
                data,
                data.tasks[:1],
                ("F",),
                mode="live",
                client=client,
                **options,
            )
    assert len(calls) == 5


@pytest.fixture
def archived(setup, tmp_path):
    data, options, plan, review, args = setup
    root = tmp_path / "PRIVATE-run"
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        evaluate(root, data, data.tasks, ("A1", "F"), mode="live", client=client, **options)
    return root, [*args, "--review", str(review), "--archive", str(root)]


def test_live_archive_contract_binds_nested_sources_and_usage(tool, archived, capsys):
    root, args = archived
    assert tool.main(args) == 0
    out = capsys.readouterr()
    assert not out.err and "PRIVATE" not in out.out and "deepseek" not in out.out
    result = json.loads(out.out)
    assert result["archive_checked"] and result["ready"]
    assert result["report_hash_status"] == result["report_replay_status"] == "matched"
    assert result["score_binding_status"] == "matched"
    assert result["runs_with_checked_ledger"] == 4 and result["runs_without_ledger"] == 0
    assert result["shared_prefix_requests"] == 6 and result["new_model_requests"] == 14
    assert result["total_input_tokens"] == result["candidate_input_tokens"] == 14 * 20
    assert result["total_output_tokens"] == result["candidate_output_tokens"] == 14 * 10
    assert result["judge_calls_without_usage"] == result["judge_input_tokens"] == 0
    assert result["failed_attempts"] == 4 and result["inspection_model_requests"] == 0
    meta = root / "manifest.json"
    original = meta.read_bytes()
    summary = json.loads(original)
    assert summary["paired_success"][0]["leave_one_group_out_pp"] == [0, 0]
    summary["paired_success"][0]["leave_one_group_out_pp"] = [0, 100]
    write_json(meta, summary)
    with pytest.raises(SystemExit) as exc:
        tool.main(args)
    assert exc.value.code == 2 and "PRIVATE" not in capsys.readouterr().err
    meta.write_bytes(original)
    row = json.loads((root / "per_task.jsonl").read_bytes().splitlines()[0])
    run = (root / row["report"]).parent
    for filename, field, value in (
        ("usage.json", "model_calls", 1),
        ("manifest.json", "dataset_hash", "0" * 64),
        ("request.json", "question", "PRIVATE"),
        ("report.json", "question", "PRIVATE"),
    ):
        path = run / filename
        original = path.read_bytes()
        write_json(path, {**json.loads(original), field: value})
        with pytest.raises(SystemExit) as exc:
            tool.main(args)
        assert exc.value.code == 2 and "PRIVATE" not in capsys.readouterr().err
        path.write_bytes(original)
    (run / "snapshots.jsonl").write_bytes(b"")
    with pytest.raises(SystemExit):
        tool.main(args)


def test_formal_reports_require_both_artifact_hash_and_replay(tool, archived, setup):
    root, _ = archived
    data, _, path, review, _ = setup
    plan = read_plan(path)
    meta = root / "manifest.json"
    manifest = read_record(meta)
    assert plan["report_files"] == manifest["report_files"] == list(REPORT_FILES)
    assert set(REPORT_FILES) <= manifest["artifact_sha256"].keys()
    for name in REPORT_FILES:
        report = root / name
        original = report.read_bytes()
        report.unlink()
        with pytest.raises(ValueError):
            batch_status(root)
        report.write_bytes(original + b"altered\n")
        with pytest.raises(ValueError):
            load_review_archive(root)
        # Even an updated file hash cannot change the report agreed by the rows.
        write_json(meta, {**manifest, **batch_fields(root, plan)})
        assert batch_status(root)["report_hash_status"] == "matched"
        with pytest.raises(ValueError, match="派生报告"):
            tool.inspect_batch(data.root, "PRIVATE-reviewer", path, review=review, archive=root)
        assert report.read_bytes() == original + b"altered\n"
        report.write_bytes(original)
        write_json(meta, manifest)
    del manifest["report_files"]
    write_json(meta, manifest)
    with pytest.raises(ValueError):
        batch_status(root)


def test_archived_reports_and_scores_legacy_scope_is_explicit_and_not_a_new_plan(
    tool, archived, setup
):
    root, _ = archived
    data, _, preview_path, review, _ = setup
    plan_path = root / "batch.json"
    plan = read_plan(plan_path)
    progress = read_record(root / "progress.json")
    del plan["report_files"], plan["batch_sha256"]
    plan["batch_sha256"] = digest_json(plan)
    write_json(plan_path, plan)
    with pytest.raises(ValueError, match="report_files"):
        check_plan(plan_path, read_plan(preview_path))
    progress.pop("snapshot_sha256")
    progress["batch_sha256"] = plan["batch_sha256"]
    for step in progress["steps"]:
        del step["score_sha256"]
    write_json(root / "progress.json", {**progress, "snapshot_sha256": digest_json(progress)})
    meta = root / "manifest.json"
    manifest = read_record(meta)
    manifest.pop("report_files")
    write_json(meta, {**manifest, **batch_fields(root, plan)})
    (root / "summary.md").unlink()
    result = tool.inspect_batch(
        data.root, "PRIVATE-reviewer", plan_path, review=review, archive=root
    )
    assert result["archive_checked"]
    assert result["report_hash_status"] == result["report_replay_status"] == "legacy_unbound"
    assert result["score_binding_status"] == "legacy_unbound"
    progress["steps"][0]["score_sha256"] = "0" * 64
    write_json(root / "progress.json", {**progress, "snapshot_sha256": digest_json(progress)})
    write_json(meta, {**manifest, **batch_fields(root, plan)})
    with pytest.raises(ValueError):
        load_review_archive(root)
    with pytest.raises(ValueError):
        batch_status(root)


def test_no_downgrade_by_removing_all_score_digests(archived):
    root, _ = archived
    progress = read_record(root / "progress.json")
    progress.pop("snapshot_sha256")
    for step in progress["steps"]:
        del step["score_sha256"]
    write_json(root / "progress.json", {**progress, "snapshot_sha256": digest_json(progress)})
    meta = root / "manifest.json"
    write_json(meta, {**read_record(meta), **batch_fields(root, read_plan(root / "batch.json"))})
    with pytest.raises(ValueError, match="评分分片"):
        batch_status(root)
    with pytest.raises(ValueError, match="评分分片"):
        load_review_archive(root)


def test_archive_cannot_move_usage_between_calls_while_preserving_totals(tool, archived, capsys):
    root, args = archived
    row = Result.model_validate_json((root / "per_task.jsonl").read_bytes().splitlines()[0])
    run = (root / row.report).parent
    path = run / "events.jsonl"
    original = path.read_bytes()
    items = [json.loads(line) for line in original.splitlines()]
    calls = [item["usage"] for item in items if item["event_type"] == "model_finished"]
    calls[0]["input_tokens"] += 1
    calls[1]["input_tokens"] -= 1
    path.write_text("".join(json.dumps(item) + "\n" for item in items), encoding="utf-8")
    with pytest.raises(SystemExit):
        tool.main(args)
    assert "PRIVATE" not in capsys.readouterr().err
    path.write_bytes(original)
    # Portable archives can omit the private DB but must disclose this limitation.
    (run / "run.sqlite3").rename(run / "withheld-private-database")
    assert tool.main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["runs_with_checked_ledger"] == 3 and result["runs_without_ledger"] == 1


def test_missing_first_review_usage_follows_shared_prefix_not_new_tokens(setup, tmp_path):
    import csv

    import compare_live_runs

    def omit_usage(request):
        reply = respond(request)
        system = json.loads(request.content)["messages"][0]
        if "的 critic。" in system["content"]:
            data = reply.json()
            del data["usage"]
            return httpx.Response(200, json=data)
        return reply

    data, options, _, _, _ = setup
    root = tmp_path / "partial-usage"
    with httpx.Client(transport=httpx.MockTransport(omit_usage)) as client:
        evaluate(root, data, data.tasks, ("A1", "F"), mode="live", client=client, **options)
    batch = compare_live_runs.Archive.read(root)
    with (root / "acceptance.csv").open(encoding="utf-8", newline="") as stream:
        full, branch, *_ = list(csv.DictReader(stream))
    assert full["model_calls_without_usage"] == "1" and full["input_tokens"] == "N/A"
    assert full["shared_model_calls_without_usage"] == "0"
    assert branch["model_calls_without_usage"] == "0"
    assert branch["shared_model_calls_without_usage"] == "1"
    assert branch["input_tokens"] == "40" and branch["output_tokens"] == "20"
    assert batch.attempts[data.tasks[0].id, "A1", 1].budget_status == "unknown"
    assert batch.summary()["usage"]["model_calls"] == 14
    assert batch.summary()["usage"]["shared_model_calls_without_usage"] == 2
    assert batch.summary()["usage"]["model_calls_without_usage"] == 2


def test_verified_prefix_accepts_legacy_omission_but_rejects_conflicting_counts(
    tool, setup, archived
):
    data, _, _, _, _ = setup
    root, _ = archived
    row = Result.model_validate_json((root / "per_task.jsonl").read_bytes().splitlines()[1])
    assert row.report is not None
    directory = (root / row.report).parent
    trace = RetrievalTrace.model_validate_json((directory / "retrieval.json").read_bytes())
    model = json.loads((root / "manifest.json").read_bytes())["model"]
    events = directory / "events.jsonl"
    items = [json.loads(line) for line in events.read_bytes().splitlines()]
    prefix = next(e["details"] for e in items if e["event_type"] == "shared_first_round")
    assert prefix.pop("model_calls_without_usage") == 0
    assert row.usage.pop("shared_model_calls_without_usage") == 0

    def verify():
        events.write_text("".join(json.dumps(item) + "\n" for item in items), encoding="utf-8")
        write_json(directory / "usage.json", row.usage)
        tool.verify_usage(directory, row, data.tasks[0], model, row.shared_from, trace)

    verify()
    for target, key in (
        (prefix, "model_calls_without_usage"),
        (row.usage, "shared_model_calls_without_usage"),
    ):
        target[key] = 1
        with pytest.raises(ValueError, match="共享用量"):
            verify()
        del target[key]


def test_archived_inference_requires_one_exact_record_per_task(tool, setup, tmp_path, monkeypatch):
    from test_probe_depth import Encoder, Scorer

    monkeypatch.setattr("researchos.tools.embedding.local_encoder", lambda _: Encoder())
    monkeypatch.setattr("researchos.tools.reranker.local_reranker", lambda _: Scorer())
    data, options, _, review, _ = setup
    options["retrieval"] = "rerank"
    root, path = tmp_path / "run", tmp_path / "plan.json"
    plan = preview(data, data.tasks, ("A1", "F"), **options)
    save_plan(path, plan)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        evaluate(root, data, data.tasks, ("A1", "F"), mode="live", client=client, **options)

    def audit():
        return tool.inspect_batch(data.root, "PRIVATE-reviewer", path, review=review, archive=root)

    monkeypatch.setattr("researchos.tools.inference.version", lambda _: "9999.0")
    assert audit()["inference"] == plan["inference"]
    row = json.loads((root / "per_task.jsonl").read_bytes().splitlines()[0])
    manifest = (root / row["report"]).parent / "manifest.json"
    original = manifest.read_text(encoding="utf-8")
    manifest.write_text('{"inference":null,' + original.lstrip()[1:], encoding="utf-8")
    with pytest.raises(ValueError):
        audit()
    meta = json.loads(original)
    del meta["inference"]
    write_json(manifest, meta)
    with pytest.raises(ValueError):
        audit()


def test_judge_usage_is_separate_and_missing_means_unknown(tool, setup, tmp_path, capsys):
    data, options, _, review, args = setup
    options["judge"] = True
    root = tmp_path / "generated-judge-fixture"
    plan = tmp_path / "bound.json"
    save_plan(plan, preview(data, data.tasks, ("A1", "F"), **options))
    args = [*args[:-1], str(plan), "--review", str(review), "--archive", str(root)]
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        evaluate(root, data, data.tasks, ("A1", "F"), mode="live", client=client, **options)
    assert tool.main(args) == 0
    receipt = json.loads(capsys.readouterr().out)
    count = receipt["judge_requests"]
    assert count > 0 and receipt["max_total_estimated_tokens"] is None
    assert receipt["judge_input_tokens"] == 20 * count
    assert receipt["total_output_tokens"] == 10 * (receipt["new_model_requests"] + count)
    path = next((root / "judge-traces").glob("*.jsonl"))
    events = [json.loads(line) for line in path.read_bytes().splitlines()]
    model = next(e for e in events if e["event_type"] == "model_finished")
    for value in (None, -1):
        if value is None:
            del model["usage"]["input_tokens"]
        else:
            model["usage"]["input_tokens"] = value
        path.write_text("".join(json.dumps(item) + "\n" for item in events), encoding="utf-8")
        if value is not None:
            with pytest.raises(SystemExit):
                tool.main(args)
            continue
        assert tool.main(args) == 0
        receipt = json.loads(capsys.readouterr().out)
        assert receipt["judge_calls_without_usage"] == 1
        assert receipt["total_input_tokens"] is receipt["judge_output_tokens"] is None
        assert receipt["candidate_input_tokens"] == 20 * receipt["new_model_requests"]


def test_resealed_order_repeat_and_usage_conflicts_are_detected(tool, archived):
    root, args = archived
    path = root / "per_task.jsonl"
    manifest = json.loads((root / "manifest.json").read_bytes())
    plan = read_plan(root / "batch.json")
    raw = path.read_bytes()
    for defect in (
        "order",
        "repeat",
        "usage",
        "shared",
        "path",
        "score",
        "judge",
        "facts",
        "timeout",
    ):
        rows = [json.loads(line) for line in raw.splitlines()]
        if defect == "order":
            rows.reverse()
        elif defect == "repeat":
            rows[0]["repeat"] = 2
        elif defect == "usage":
            rows[0]["usage"]["model_calls"] -= 1
            rows[1]["usage"]["model_calls"] += 1
        elif defect == "shared":
            rows[1]["shared_from"] = rows[3]["shared_from"]
        elif defect == "score":
            rows[0].update(success=True, failures=[], normalized_success=True)
        elif defect == "judge":
            rows[0].update(semantic_supported=1, semantic_judged=1)
        elif defect == "facts":
            rows[0]["facts"] += 1
        elif defect == "timeout":
            rows[0]["timeout"] = not rows[0]["timeout"]
        else:
            rows[0]["trace"] = "../PRIVATE/events.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        write_json(root / "manifest.json", {**manifest, **batch_fields(root, plan)})
        with pytest.raises(SystemExit):
            tool.main(args)


def test_resealed_recall_must_match_verified_trace_and_annotations(tool, archived):
    root, args = archived
    path = root / "retrieval.jsonl"
    raw = path.read_bytes()
    manifest = json.loads((root / "manifest.json").read_bytes())
    plan = read_plan(root / "batch.json")
    for field in ("missing", "candidate_hits", "returned_hits", "covered", "recall_at_k", "rerank"):
        rows = [json.loads(line) for line in raw.splitlines()]
        row = rows[0]
        if field == "missing":
            row.pop("recall")
        elif field == "rerank":
            # Even an internally consistent comparison needs an observed reranking step.
            row["rerank"] = {
                "before": row["recall"],
                "after": row["recall"],
                "outside_pool": row["recall"]["targets"] - row["recall"]["candidate_hits"],
                "pairs": 0,
                "duration_ms": 0,
            }
        else:
            row["recall"][field] = int(row["recall"][field] == 0)
        path.write_text("".join(json.dumps(item) + "\n" for item in rows), encoding="utf-8")
        write_json(root / "manifest.json", {**manifest, **batch_fields(root, plan)})
        with pytest.raises(SystemExit) as exc:
            tool.main(args)
        assert exc.value.code == 2


def test_judge_counts_require_matching_trace_and_configured_plan(tool, setup, tmp_path):
    data, options, plan, review, _ = setup
    options["judge"] = True
    root = tmp_path / "judge"
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        evaluate(root, data, data.tasks, ("F",), mode="live", client=client, **options)
    with pytest.raises(ValueError):
        tool.inspect_batch(data.root, "PRIVATE-reviewer", plan, review=review, archive=root)
    actual = root / "batch.json"
    (root / "score-parts").rename(root / "withheld-working-copies")
    result = tool.inspect_batch(data.root, "PRIVATE-reviewer", actual, review=review, archive=root)
    assert result["ready"] and result["judge_requests"] == 2
    assert result["score_binding_status"] == "matched"
    path, meta = root / "per_task.jsonl", root / "manifest.json"
    original = path.read_bytes()
    manifest = read_record(meta)
    rows = [json.loads(line) for line in original.splitlines()]
    assert rows[0]["semantic_supported"] == rows[0]["semantic_judged"] == 1
    rows[0]["semantic_supported"] = 0  # Plausible count, contrary to the confirmed verdict.
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    write_json(meta, {**manifest, **batch_fields(root, read_plan(actual))})
    with pytest.raises(ValueError, match="评分分片"):
        tool.inspect_batch(data.root, "PRIVATE-reviewer", actual, review=review, archive=root)
    path.write_bytes(original)
    write_json(meta, manifest)
    next((root / "judge-traces").glob("*.jsonl")).unlink()
    with pytest.raises(ValueError):
        tool.inspect_batch(data.root, "PRIVATE-reviewer", actual, review=review, archive=root)
