"""Temporary archive contracts only. No evaluation inputs, providers or network."""

import json
from pathlib import Path

import pytest

from researchos.config import Settings
from researchos.evaluation.artifacts import VERSION
from researchos.evaluation.batch import batch_fields, digest_json, preview, save_plan, task_budgets
from researchos.evaluation.dataset import FILES, Corpus, DatasetManifest, FrozenDataset, PublicTask
from researchos.evaluation.progress import Journal
from researchos.evaluation.quality import Result, aggregate
from researchos.evaluation.scoring import SCORING_VERSION
from researchos.storage import write_json, write_jsonl
from researchos.tools.hybrid import profile
from researchos.tools.local import Fixture


@pytest.fixture
def tool(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    import compare_live_runs

    return compare_live_runs


def archive(root, mode, *, size=2, bound=False, independent=False, legacy_groups=False):
    root.mkdir()
    tasks = tuple(
        PublicTask(
            id=f"private-{i:02}",
            topic_group=f"private-topic-{i}" if independent else "private",
            split="frozen",
            category="fact_check" if i % 2 == 0 else "synthesis",
            question=f"private-question-{i}",
            corpus_id=f"private-corpus-{i}" if independent else "private",
        )
        for i in range(size)
    )

    def corpus(key):
        passage = Fixture(
            id="p1",
            title="Private fixture",
            text=f"Test passage for {key}.",
            source_type="paper",
            tags=(),
            canonical_url=f"https://example.org/{key}",
        )
        return Corpus(id=key, documents=(passage,))

    dataset = FrozenDataset(
        root,
        DatasetManifest(
            version="private-split",
            sha256={name: "a" * 64 for name in FILES},
            split_counts={"frozen": size, "dev": 0},
        ),
        tasks,
        {task.corpus_id: corpus(task.corpus_id) for task in tasks},
    )
    rows, traces = [], []
    strategies = ("F", "A1")
    for i, task in enumerate(tasks):
        for strategy in strategies:
            for repeat in (1, 2):
                shared = strategy == "A1"
                usage = dict(
                    model_calls=2 if shared else 4,
                    shared_model_calls=2 if shared else 0,
                    local_tool_calls=0 if shared else 1,
                    shared_local_tool_calls=int(shared),
                    input_tokens=30,
                    output_tokens=11,
                    external_tool_calls=0,
                    unknown_operations=0,
                    model_calls_without_usage=0,
                    token="private-token",
                )
                success = repeat == 1 if mode == "baseline" else i % 2 == 0 or repeat == 1
                row = Result(
                    task_id=task.id,
                    category=task.category,
                    strategy=strategy,
                    repeat=repeat,
                    label_status="draft",
                    required=1,
                    success=success,
                    matched=("private",) if success else (),
                    normalized_success=success,
                    normalized_matched=("private",) if success else (),
                    failures=() if success else ("引用无法定位",),
                    retrieved=("private",),
                    citation_valid=3 if success and repeat == 2 else 1,
                    citation_total=1 if repeat == 1 else 3,
                    abstention_expected=False,
                    elapsed_seconds=float(repeat),
                    usage=usage,
                    shared_from=f"private-{i}-{repeat}" if shared else None,
                    report=f"private-{i}-{repeat}/report.json",
                    stop_reason="evidence_sufficient",
                )
                rows.append(row)
                target = "ev-" + "a" * 16
                step = dict(
                    method="lexical" if mode == "baseline" else mode,
                    round=1,
                    task=1,
                    supplement=False,
                    shared=shared,
                    duration_ms=1,
                    limit=5,
                    candidate_ids=[target],
                    returned_ids=[target],
                    merged_ids=[target],
                )
                traces.append(
                    dict(
                        task_id=task.id,
                        strategy=strategy,
                        repeat=repeat,
                        elapsed_seconds=row.elapsed_seconds,
                        usage=usage,
                        stop_reason=row.stop_reason,
                        corpus_matches=True,
                        required=1,
                        trace=dict(searches=[step], complete_ranking=True),
                        target_ids={"private": target},
                        ranks={"private": [1]},
                        outcomes={"private": "not_selected"},
                        counts={"not_selected": 1},
                        initial_retrieved=["private"],
                        retrieved=["private"],
                        added_evidence=0,
                        added_target_ids=[],
                        gained_aspects=[],
                        recall=dict(
                            targets=1,
                            candidate_hits=1,
                            returned_hits=1,
                            required=1,
                            covered=1,
                            candidate_recall=1,
                            recall_at_k=1,
                            aspect_coverage=1,
                        ),
                    )
                )
    write_jsonl(root / "per_task.jsonl", rows if mode == "baseline" else rows[::-1])
    write_jsonl(root / "review_packets.jsonl", ())
    (root / "retrieval.jsonl").write_text("".join(json.dumps(item) + "\n" for item in traces))
    manifest = dict(
        version=VERSION,
        dataset=dataset.manifest.model_dump(),
        suite="frozen",
        mode="live",
        strategies=strategies,
        seed=42,
        repeats=2,
        model="private-model",
        passage_limit=5,
        tasks=size,
        attempts=len(rows),
        task_budgets=task_budgets(tasks),
        retrieval="frozen_published_papers",
        retriever=profile(mode),
        candidate_requests=12 * size,
        judge_requests=0,
        shared_prefixes=2 * size,
        system_errors=0,
    )
    if bound:
        plan = preview(
            dataset,
            tasks,
            strategies,
            suite="frozen",
            seed=42,
            repeats=2,
            retrieval=mode,
            settings=Settings(
                _env_file=None, llm_model="private-model", llm_base_url="https://example.invalid"
            ),
            judge=False,
        )
        # This minimal paired fixture predates derived-file and score commitments.
        del plan["report_files"], plan["batch_sha256"]
        if legacy_groups:
            del plan["paper_groups"]
        plan["batch_sha256"] = digest_json(plan)
        save_plan(root / "batch.json", plan)
        journal = Journal(root, plan)
        for row in sorted(rows, key=lambda r: (r.task_id, r.repeat, r.strategy != "F")):
            journal.start(row.strategy)
            journal.finish(False, row.usage)
        for index in range(len(rows)):
            journal.score(index, 0)
        manifest.update(batch_fields(root, plan))
    write_json(root / "manifest.json", manifest)
    return root


@pytest.fixture
def pair(tmp_path):
    return archive(tmp_path / "private-left", "baseline"), archive(
        tmp_path / "private-right", "bm25"
    )


def change(root, **updates):
    path = root / "manifest.json"
    write_json(path, {**json.loads(path.read_bytes()), **updates})


def test_bound_runs_share_controls_not_digests_and_export_only_safe_counts(tool, tmp_path, capsys):
    left = archive(tmp_path / "private-a", "baseline", bound=True)
    right = archive(tmp_path / "private-b", "bm25", bound=True)
    assert tool.main(["--baseline", str(left), "--candidate", str(right)]) == 0
    raw = capsys.readouterr().out
    assert all(
        fragment not in raw for fragment in ("private", "ev-", "example.invalid", str(tmp_path))
    )
    result = json.loads(raw)
    assert result["unavailable_controls"] == [] and result["comparison_model_requests"] == 0
    assert result["baseline"]["batch_sha256"] != result["candidate"]["batch_sha256"]
    assert result["baseline"]["usage"]["model_calls"] == 24
    assert result["baseline"]["usage"]["shared_model_calls"] == 8
    f = result["strategies"]["F"]
    assert [(r["case"], r["repeat"]) for r in f["paired_attempts"]] == [
        (1, 1),
        (1, 2),
        (2, 1),
        (2, 2),
    ]
    assert f["paired_attempts"][1]["baseline"]["citation_validity"] == [1, 3]
    assert f["by_category"]["fact_check"]["strict_delta_pp"] == 50
    assert f["by_category"]["synthesis"]["strict_delta_pp"] == 0
    total = f["overall"]
    assert total["strict_delta_pp"] == 25 and total["improved_tasks"] == total["tied_tasks"] == 1
    assert total["bootstrap_95_pp"] is None and total["attempts_per_arm"] == 4
    assert total["paired_groups"] == 1 and total["bootstrap_status"] == "insufficient_groups"
    assert all(row["paper_group"] == 1 for row in f["paired_attempts"])
    side = total["candidate"]
    assert (
        side["strict_success"]["known_numerator"] == 3 and side["strict_success"]["macro"] == 0.75
    )
    assert side["returned_recall"]["macro"] == side["candidate_recall"]["macro"] == 1
    assert side["mean_seconds"] == 1.5
    assert side["citation_validity"]["macro"] == pytest.approx(5 / 6)
    assert side["citation_validity"]["known_numerator"] == 6
    assert side["citation_validity"]["known_denominator"] == 8
    (right / "retrieval.jsonl").write_bytes(b"")
    with pytest.raises(ValueError):
        tool.compare(left, right)


def test_failures_unknown_usage_missing_or_ambiguous_traces_stay_visible(tool, pair):
    left, right = pair
    path = left / "per_task.jsonl"
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    rows[0].update(success=False, normalized_success=False, failures=["状态错误"], usage={})
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    change(left, candidate_requests=None, system_errors=1)
    traces = right / "retrieval.jsonl"
    traces.write_bytes(traces.read_bytes() * 2)
    result = tool.compare(left, right)
    assert "temperature" in result["unavailable_controls"]
    f = result["strategies"]["F"]["overall"]
    first = f["baseline"]
    assert first["system_errors"] == 1 and first["failed_attempts"] == 3
    assert (
        first["strict_success"]["macro"] == 0.25
        and first["strict_success"]["known_denominator"] == 4
    )
    assert first["usage"]["model_calls"] is first["citation_validity"]["macro"] is None
    assert first["returned_recall"]["unknown_attempts"] == 1
    assert f["macro_delta_pp"]["returned_recall"] is None
    assert first["failure_reasons"]["状态错误"] == 1
    assert f["candidate"]["returned_recall"]["unknown_attempts"] == 4
    assert f["candidate"]["returned_recall"]["known_denominator"] is None


def test_paired_fallback_keeps_retrieval_and_spend_but_not_excerpt_credit(tool, pair):
    left, right = pair
    for path in pair:
        change(path, scoring_version=SCORING_VERSION)
    path = left / "per_task.jsonl"
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    traces = left / "retrieval.jsonl"
    diagnostics = [json.loads(line) for line in traces.read_bytes().splitlines()]
    diagnostics[1]["stop_reason"] = "writer_failed"
    traces.write_text("".join(json.dumps(row) + "\n" for row in diagnostics))
    rows[1].update(
        failures=["模型写作失败"], stop_reason="writer_failed", citation_valid=0, citation_total=0
    )
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    summary = tool.compare(left, right)["strategies"]["F"]["overall"]["baseline"]
    assert summary["citation_validity"]["unknown_attempts"] == 1
    assert summary["citation_validity"]["known_denominator"] == 5
    assert summary["strict_success"]["known_denominator"] == 4
    assert summary["returned_recall"]["macro"] == 1 and summary["usage"]["model_calls"] == 16
    clean = rows[1].copy()
    for conflict in (
        dict(success=True, failures=[]),
        dict(normalized_success=True),
        dict(semantic_calls=1),
        dict(facts=1, supported_facts=1),
        dict(citation_valid=1, citation_total=1),
    ):
        rows[1] = {**clean, **conflict}
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
        with pytest.raises(ValueError, match="写作失败"):
            tool.compare(left, right)
    # The old writer fallback carried positive excerpt counters. It remains readable
    # under its original version, but cannot be paired with a different rubric.
    change(left, scoring_version="phase11-v2")
    with pytest.raises(ValueError, match="配置不一致"):
        tool.compare(left, right)
    change(right, scoring_version="phase11-v2")
    assert tool.compare(left, right)["strategies"]["F"]["overall"]["baseline"] == summary
    old = Result.model_validate(rows[1]).model_copy(
        update={"facts": 1, "supported_facts": 1, "semantic_calls": 1}
    )
    regular = Result.model_validate(rows[0]).model_copy(update={"facts": 2, "supported_facts": 1})
    metrics = {m.name: m for m in aggregate("F", [regular, old])}
    assert metrics["Citation Validity"].denominator == 1
    assert metrics["Fact Coverage"].value == 0.5
    assert metrics["Facts"].value == 2 and metrics["Semantic Judge Calls"].value == 1


def test_incomplete_or_crossed_pairing_is_rejected(tool, pair):
    left, right = pair
    with pytest.raises(ValueError, match="不同检索"):
        tool.compare(left, left)
    path = right / "per_task.jsonl"
    original = path.read_bytes().splitlines()
    for replacement in (
        None,
        {"repeat": 1},
        {"repeat": 3},
        {"category": "comparison"},
        {"task_id": "other"},
        {"strategy": "B0"},
        {"category": "private-path"},
        {"shared_from": "wrong-repeat"},
    ):
        rows = original[1:]
        if replacement is not None:
            rows.append(json.dumps({**json.loads(original[0]), **replacement}).encode())
        path.write_bytes(b"\n".join(rows))
        with pytest.raises(ValueError):
            tool.compare(left, right)


def test_trace_claiming_no_search_cannot_override_recorded_usage(tool, pair):
    left, right = pair
    path = left / "retrieval.jsonl"
    records = [json.loads(line) for line in path.read_bytes().splitlines()]
    records[0]["trace"]["searches"] = []
    records[0]["recall"].update(
        candidate_hits=0, returned_hits=0, candidate_recall=0, recall_at_k=0
    )
    path.write_text("".join(json.dumps(row) + "\n" for row in records))
    report = tool.compare(left, right)["strategies"]["F"]
    assert report["paired_attempts"][0]["baseline"]["returned_recall"] is None
    assert report["overall"]["baseline"]["returned_recall"]["unknown_attempts"] == 1


def test_manifest_identity_control_and_budget_changes_are_rejected(tool, pair):
    left, right = pair
    path = right / "manifest.json"
    meta = json.loads(path.read_bytes())
    budget = meta["task_budgets"]
    altered = {**budget, "private-00": {**budget["private-00"], "max_models": 5}}
    dataset = meta["dataset"]
    bad_hashes = {**dataset["sha256"], FILES[1]: "b" * 64}
    for updates in (
        dict(model="other"),
        dict(seed=3),
        dict(repeats=3),
        dict(passage_limit=6),
        dict(suite="dev"),
        dict(dataset={**dataset, "sha256": bad_hashes}),
        dict(dataset={**dataset, "sha256": {}}),
        dict(task_budgets=altered),
        dict(retriever={**meta["retriever"], "version": 2}),
        dict(temperature=0),
        dict(endpoint_sha256="f" * 64),
        dict(prompt_version="v2"),
        dict(judge_enabled=False),
        dict(scoring_version=VERSION),
        dict(strategies=["F", "F"]),
        dict(candidate_requests=99),
    ):
        write_json(path, {**meta, **updates})
        with pytest.raises(ValueError):
            tool.compare(left, right)


def test_scoring_version_separate_from_archive_format_and_explicit_subset(tool, pair):
    left, right = pair
    for root in pair:
        dataset = json.loads((root / "manifest.json").read_bytes())["dataset"]
        dataset["split_counts"]["frozen"] += 1
        change(root, dataset=dataset, scoring_version="phase11-v2", temperature=0)
    report = tool.compare(left, right)
    assert (
        not report["full_split"] and report["frozen_tasks"] == 3 and report["selected_tasks"] == 2
    )
    assert "scoring_version" not in report["unavailable_controls"]
    change(right, scoring_version="different")
    with pytest.raises(ValueError):
        tool.compare(left, right)


def test_interval_resamples_tasks_not_repeats(tool, tmp_path):
    a = archive(tmp_path / "a", "baseline", size=20, bound=True, independent=True)
    b = archive(tmp_path / "b", "bm25", size=20, bound=True, independent=True)
    report = tool.compare(a, b)
    assert report == tool.compare(a, b)
    f = report["strategies"]["F"]
    assert f["overall"]["paired_groups"] == 20 and f["overall"]["bootstrap_status"] == "estimated"
    assert f["overall"]["leave_one_group_out_pp"] == pytest.approx([450 / 19, 500 / 19])
    low, high = f["overall"]["bootstrap_95_pp"]
    assert 0 < low < 25 < high < 50
    assert f["by_category"]["synthesis"]["bootstrap_95_pp"] is None


@pytest.mark.parametrize("legacy", [False, True])
def test_twenty_questions_on_one_paper_or_without_group_metadata_do_not_get_intervals(
    tool, tmp_path, legacy
):
    a = archive(tmp_path / "a", "baseline", size=20, bound=True, legacy_groups=legacy)
    b = archive(tmp_path / "b", "bm25", size=20, bound=True, legacy_groups=legacy)
    report = tool.compare(a, b)
    stats = report["strategies"]["F"]["overall"]
    assert stats["strict_delta_pp"] == 25 and stats["bootstrap_95_pp"] is None
    assert stats["leave_one_group_out_pp"] is None
    assert stats["paired_groups"] == (None if legacy else 1)
    assert stats["bootstrap_status"] == ("unknown_groups" if legacy else "insufficient_groups")
    assert ("paper_groups" in report["unavailable_controls"]) == legacy
    different = archive(tmp_path / "c", "bm25", size=20, bound=True, independent=True)
    with pytest.raises(ValueError, match="配置不一致"):
        tool.compare(a, different)


def test_cli_error_never_prints_path_or_input(tool, pair, capsys):
    left, right = pair
    change(right, category="private", model=["private"])
    with pytest.raises(SystemExit) as exc:
        tool.main(["--baseline", str(left), "--candidate", str(right)])
    assert exc.value.code == 2 and "private" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "field",
    [
        "candidate_requests",
        "judge_requests",
        "task_budgets",
        "paper_groups",
        "retrieval",
        "scoring_version",
        "progress.json",
        "batch.json",
        "review_packets.jsonl",
        "per_task.jsonl",
    ],
)
def test_bound_archive_detects_changed_usage_metadata_and_artifacts(tmp_path, field):
    from researchos.evaluation.progress import batch_status

    path = archive(tmp_path / "bound", "baseline", bound=True)
    assert batch_status(path)["state"] == "exported"
    if field in ("candidate_requests", "judge_requests"):
        change(path, **{field: 100})
    elif field == "batch.json":
        plan = json.loads((path / field).read_bytes())
        write_json(path / field, {**plan, "repeats": 5})
    elif "." in field:
        file = path / field
        file.write_bytes(file.read_bytes() + b"\n")
    else:
        change(path, **{field: "other"})
    with pytest.raises(ValueError):
        batch_status(path)


def test_comparison_distinguishes_missing_normalized_score_and_no_sources(tool, pair):
    left, right = pair
    for path in [left / "per_task.jsonl", right / "per_task.jsonl"]:
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        for row in rows:
            row.update(retrieved=[], evidence_required=0)
            if row["failures"]:
                row["failures"] = ["private diagnostic"]
        if path.parent == left:
            del rows[0]["normalized_success"]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    results = tool.compare(left, right)
    assert "private" not in json.dumps(results)
    group = results["strategies"]["F"]["overall"]
    assert group["macro_delta_pp"]["normalized_success"] is None
    assert group["macro_delta_pp"]["strict_success"] == group["strict_delta_pp"] == 25
    assert group["baseline"]["retrieved_aspects"]["zero_denominators"] == 4
    assert group["macro_delta_pp"]["retrieved_aspects"] is None
    assert group["alignment"]["retrieved_aspects"]["neither_valid"] == 4
    assert group["alignment"]["retrieved_aspects"]["complete_tasks"] == 0
    assert group["baseline"]["failure_reasons"] == {"other": 2}
