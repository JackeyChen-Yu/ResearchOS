"""No network, no live evaluation. Unit fixtures exercise budget and reporting contracts."""

import json
from pathlib import Path

import httpx
import pytest
from test_phase2_live import output, settings
from test_phase4_evaluation import dataset as dataset

from researchos.cli import build_parser, main
from researchos.evaluation import cli, quality
from researchos.evaluation.batch import check_plan, digest_json, preview, read_plan, save_plan
from researchos.evaluation.dataset import file_hash, freeze
from researchos.evaluation.judge import judge_packet
from researchos.evaluation.progress import Journal, batch_status
from researchos.evaluation.scoring import PacketClaim, PacketEvidence, ReviewPacket
from researchos.storage import write_json


@pytest.mark.parametrize("flags", [["--allow"], ["--allow-pa"], ["--dry-run", "--allow-paid"]])
def test_abbreviated_or_contradictory_consent_is_invalid(flags):
    with pytest.raises(SystemExit) as exc:
        build_parser().parse_args(["eval", *flags])
    assert exc.value.code == 2


def test_extension_preview_and_hard_limit_precede_settings(dataset, tmp_path, monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    import run_qasper_extensions as extension

    monkeypatch.setattr(extension, "load_settings", lambda: pytest.fail("settings"))
    template = dataset.tasks[0]
    label = dataset.labels()[template.id]

    def sample(name, ids):
        tasks = tuple(
            template.model_copy(
                update={
                    "id": key,
                    "topic_group": key.split("-")[0],
                    "question": extension.PREFIX + template.question,
                }
            )
            for key in ids
        )
        labels = tuple(label.model_copy(update={"id": t.id}) for t in tasks)
        root = tmp_path / name
        freeze(root, tasks, tuple(dataset.corpora.values()), labels, version="test")
        return root

    memory = sample("memory", [f"p{i}-t{turn}" for i in range(6) for turn in (1, 2)])
    plan = extension.Plan(version=1, tasks=(extension.fixed_query(template.question),))
    dst = tmp_path / "result"

    def args(size):
        ids = [f"q{i}" for i in range(size)]
        root = sample(f"sample-{size}", ids)
        write_json(root / "initial_plans.json", {key: plan.model_dump() for key in ids})
        return [
            "--qasper",
            str(root),
            "--schedule",
            str(root),
            "--memory",
            str(memory),
            "--output",
            str(dst),
        ]

    valid = args(1)
    extension.main([*valid, "--dry-run"])
    assert json.loads(capsys.readouterr().out)["max_model_requests"] == 189
    for flags in ([], ["--allow"], ["--allow-pa"], ["--dry-run", "--allow-paid"]):
        with pytest.raises(SystemExit) as exc:
            extension.main([*valid, *flags])
        assert exc.value.code == 2
    over = args(19)  # 19 * (9 + 2 * 9) + 6 * 3 * 9 = 675, above the 662 cap.
    for flag in ("--dry-run", "--allow-paid"):
        with pytest.raises(SystemExit) as exc:
            extension.main([*over, flag])
        assert exc.value.code == 2 and "662" in capsys.readouterr().err
    write_json(tmp_path / "sample-1" / "initial_plans.json", {})
    with pytest.raises(SystemExit) as exc:
        extension.main([*valid, "--allow-paid"])
    assert exc.value.code == 2 and "调度计划" in capsys.readouterr().err
    assert not dst.exists()


def batch(dataset, **changes):
    args = dict(
        suite="frozen", seed=1, repeats=1, retrieval="baseline", settings=settings(), judge=False
    )
    args.update(changes)
    return preview(dataset, dataset.tasks, ("A1", "F"), **args)


def test_plan_roundtrip_contains_neither_credentials_nor_raw_material(
    dataset, tmp_path, monkeypatch, capsys
):
    cfg = settings().model_copy(update={"llm_api_key": type(settings().llm_api_key)("")})
    monkeypatch.setattr(cli, "load_settings", lambda: cfg)
    monkeypatch.setattr(cli, "evaluate", lambda *a, **k: pytest.fail("provider"))
    path = tmp_path / "plan.json"
    args = [
        "eval",
        "--dataset",
        str(dataset.root),
        "--strategy",
        "F",
        "--strategy",
        "B1",
        "--judge",
        "--repeat",
        "2",
    ]
    assert main([*args, "--dry-run", "--write-plan", str(path)]) == 0
    plan = read_plan(path)
    assert json.loads(capsys.readouterr().out) == plan
    assert plan["attempts"] == 4
    assert plan["max_total_model_requests"] == 48 and plan["max_judge_requests"] == 12
    assert plan["max_local_searches"] == 24 and plan["review_sample_by_category"] == {
        "fact_check": 1
    }
    assert plan["scoring_version"] != plan["archive_version"]
    assert not any(
        text in json.dumps(plan)
        for text in ("https:", "mock-openalex", "mechanism", "p0", str(tmp_path))
    )
    assert main([*args, "--dry-run", "--plan", str(path)]) == 0
    assert main([*args, "--plan", str(path)]) == 2
    assert "--allow-paid" in capsys.readouterr().err
    assert main([*args, "--dry-run", "--write-plan", str(path)]) == 2
    assert read_plan(path) == plan
    assert main([*args, "--write-plan", str(path)]) == 2
    assert main([*args, "--human-reviews", str(path), "--dry-run"]) == 2


@pytest.mark.parametrize(
    "option", ["seed", "repeats", "retrieval", "judge", "model", "endpoint", "order", "budget"]
)
def test_plan_drift_requires_a_new_preview(option, dataset, tmp_path):
    path = tmp_path / "plan.json"
    save_plan(path, batch(dataset))
    if option == "order":
        plan = preview(
            dataset,
            dataset.tasks,
            ("F", "A1"),
            suite="frozen",
            seed=1,
            repeats=1,
            retrieval="baseline",
            settings=settings(),
            judge=False,
        )
    elif option == "budget":
        plan = preview(
            dataset,
            [dataset.tasks[0].model_copy(update={"max_models": 10})],
            ("A1", "F"),
            suite="frozen",
            seed=1,
            repeats=1,
            retrieval="baseline",
            settings=settings(),
            judge=False,
        )
    else:
        new = {
            "seed": {"seed": 4},
            "repeats": {"repeats": 2},
            "retrieval": {"retrieval": "rrf"},
            "judge": {"judge": True},
            "model": {"settings": settings().model_copy(update={"llm_model": "changed"})},
            "endpoint": {
                "settings": settings().model_copy(update={"llm_base_url": "https://other.invalid"})
            },
        }
        plan = batch(dataset, **new[option])
    with pytest.raises(ValueError, match="不一致"):
        check_plan(path, plan)
    assert "mock-deepseek" not in path.read_text(encoding="utf8")


@pytest.mark.parametrize("field", ["llm_base_url", "llm_model"])
def test_provider_whitespace_cannot_change_requests_silently(dataset, field):
    with pytest.raises(ValueError, match="空格"):
        batch(
            dataset,
            settings=settings().model_copy(update={field: getattr(settings(), field) + " "}),
        )


def test_malformed_or_modified_receipts_rejected(dataset, tmp_path):
    path = tmp_path / "plan.json"
    path.write_text('{"max_model_requests":0,' + json.dumps(batch(dataset))[1:])
    with pytest.raises(ValueError):
        read_plan(path)
    changed = {**batch(dataset), "attempts": 7}
    write_json(path, changed)
    with pytest.raises(ValueError):
        read_plan(path)
    del changed["batch_sha256"]
    write_json(path, {**changed, "batch_sha256": digest_json(changed)})
    with pytest.raises(ValueError):
        read_plan(path)


def test_interruption_is_read_only_and_has_no_assumed_usage(dataset, tmp_path, monkeypatch, capsys):
    def stop(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(quality, "execute", stop)
    with (
        httpx.Client(
            transport=httpx.MockTransport(lambda request: pytest.fail("network"))
        ) as client,
        pytest.raises(KeyboardInterrupt),
    ):
        quality.evaluate(
            tmp_path,
            dataset,
            dataset.tasks,
            ("A1", "F"),
            suite="frozen",
            seed=1,
            mode="live",
            repeats=2,
            settings=settings(),
            client=client,
        )
    monkeypatch.setattr(cli, "load_settings", lambda: pytest.fail("settings"))
    path = tmp_path / "progress.json"
    original = path.read_bytes()
    assert b"paper" not in original and b"mechanism" not in original
    assert main(["eval", "--batch-status", str(tmp_path)]) == 0
    state = json.loads(capsys.readouterr().out)
    assert state["state"] == "unfinished" and state["not_started"] == 3
    assert state["generation_unconfirmed"] == 1 and state["generation_errors"] == 0
    assert state["unknown_request_counts"] == 1 and state["total_model_requests"] is None
    assert state["inspection_model_requests"] == state["scored"] == 0
    assert path.read_bytes() == original and not (tmp_path / "manifest.json").exists()
    assert main(["eval", "--batch-status", str(tmp_path), "--judge"]) == 2


def test_shared_counts_and_an_unconfirmed_judge_are_not_billed_twice(dataset, tmp_path):
    plan = batch(dataset, judge=True)
    save_plan(tmp_path / "batch.json", plan)
    journal = Journal(tmp_path, plan)
    assert batch_status(tmp_path)["not_started"] == 2
    journal.start("F")
    journal.finish(False, {})
    journal.start("A1")
    journal.finish(True, {"model_calls": 2, "shared_model_calls": 4})
    state = batch_status(tmp_path)
    assert state["generation_errors"] == 1 and state["awaiting_score"] == 2
    assert state["known_model_requests"] == 2 and state["new_model_requests"] is None
    journal.score(0)
    assert batch_status(tmp_path)["judge_requests"] is None
    journal.score(0, 1, {"model_calls": 6, "shared_model_calls": 0})
    journal.score(1, 0)
    state = batch_status(tmp_path)
    assert state["scored"] == 2 and state["state"] == "unfinished"
    assert state["total_model_requests"] == 9 and state["shared_prefix_requests"] == 4


@pytest.mark.parametrize(
    "bad", ["hash", "order", "judge", "limit", "shared", "incomplete", "second"]
)
def test_snapshot_must_follow_the_approved_batch(dataset, tmp_path, bad):
    plan = batch(dataset)
    save_plan(tmp_path / "batch.json", plan)
    journal = Journal(tmp_path, plan)
    journal.start("A1" if bad == "order" else "F")
    journal.finish(
        False,
        {
            "model_calls": 19 if bad == "limit" else 2,
            "shared_model_calls": 1 if bad == "shared" else 0,
        },
    )
    if bad != "incomplete":
        journal.start("A1")
        journal.finish(False, {})
    journal.score(int(bad == "second"), int(bad == "judge"))
    if bad == "hash":
        path = tmp_path / "progress.json"
        write_json(path, {**json.loads(path.read_bytes()), "snapshot_sha256": "a" * 64})
    with pytest.raises(ValueError):
        batch_status(tmp_path)


@pytest.mark.parametrize(
    "bad", ["modified", "pattern", "forbidden", "source", "duplicate", "empty"]
)
def test_invalid_grading_never_reaches_candidates(dataset, tmp_path, monkeypatch, bad):
    path = dataset.root / "grader_only.jsonl"
    data = json.loads(path.read_bytes())
    aspect = data["aspects"][0]
    if bad == "pattern":
        aspect["patterns"] = ["("]
    elif bad == "forbidden":
        data["forbidden"] = ["["]
    elif bad == "source":
        aspect["source_groups"] = [["private-unknown"]]
    elif bad == "duplicate":
        data["aspects"].append(aspect)
    elif bad == "empty":
        aspect["source_groups"] = [[]]
    write_json(path, data)
    if bad != "modified":
        dataset.manifest.sha256[path.name] = file_hash(path)
    else:
        path.write_bytes(path.read_bytes() + b"\n")
    monkeypatch.setattr(quality, "execute_public", lambda *a, **k: pytest.fail("candidate"))
    with pytest.raises(ValueError, match="评分文件") as error:
        quality.evaluate(
            tmp_path,
            dataset,
            dataset.tasks,
            ("F",),
            suite="frozen",
            seed=1,
            mode="live",
            repeats=1,
            settings=settings(),
        )
    assert "private-unknown" not in str(error.value)
    assert not (tmp_path / "batch.json").exists()


def row(**changes):
    values = dict(
        task_id="t",
        category="fact_check",
        strategy="F",
        repeat=1,
        label_status="draft",
        success=True,
        required=2,
        abstention_expected=False,
        elapsed_seconds=1,
        usage={},
    )
    return quality.Result(**{**values, **changes})


def test_totals_exclude_unknown_usage_and_invalid_counters():
    results = [
        row(usage=dict(model_calls=3, cost=0.4, input_tokens=41, output_tokens=17)),
        row(
            repeat=2,
            usage=dict(
                model_calls=True,
                cost=float("nan"),
                model_calls_without_usage=1,
                input_tokens=30,
                output_tokens=5,
            ),
        ),
        row(
            repeat=3,
            usage=dict(model_calls=-1, cost=False, model_calls_without_usage=-2, input_tokens=1),
        ),
    ]
    scores = {r.name: r for r in quality.aggregate("F", results)}
    for name, subtotal in [
        ("Model Requests", 3),
        ("Input Tokens", 41),
        ("Output Tokens", 17),
        ("Known Cost", 0.4),
    ]:
        assert scores[name].value is None and scores[name].samples == 1
        assert scores[name + " Unknown Runs"].value == 2
        assert scores[name.removeprefix("Known ") + " Known Subtotal"].value == subtotal
    assert scores["Cost per Success"].value is None


def test_evidence_denominator_counts_only_annotated_sources():
    entries = [row(evidence_required=0), row(repeat=2, evidence_required=1, retrieved=("one",))]
    scores = {m.name: m for m in quality.aggregate("F", entries)}
    metric = scores["All Required Evidence Retrieved"]
    assert metric.numerator == metric.denominator == metric.value == 1


def test_system_error_is_a_failed_task_but_not_a_retrieval_miss():
    known = row(evidence_required=1, retrieved=("one",))
    failed = row(repeat=2, success=False, failures=("状态错误",), evidence_required=1)
    scores = {m.name: m for m in quality.aggregate("F", [known, failed])}
    metric = scores["All Required Evidence Retrieved"]
    assert metric.numerator == metric.denominator == metric.value == 1
    assert scores["All Required Evidence Retrieved Unknown Runs"].value == 1
    assert scores["Task Success Rate"].value == 0.5
    unavailable = {m.name: m for m in quality.aggregate("F", [failed])}
    assert unavailable["All Required Evidence Retrieved"].value is None
    missed = row(success=False, failures=("检索缺失",), evidence_required=1)
    scored = {m.name: m for m in quality.aggregate("F", [missed, failed])}
    assert scored["All Required Evidence Retrieved"].value == 0
    assert scored["All Required Evidence Retrieved"].denominator == 1


def test_paired_rejects_unmatched_repeats_and_duplicates():
    with pytest.raises(ValueError, match="序号"):
        quality.paired([row(), row(strategy="A1", repeat=2)], ("F", "A1"), 1)
    with pytest.raises(ValueError, match="重复"):
        quality.paired([row(), row(), row(strategy="A1")], ("F", "A1"), 1)


def test_missing_judge_pairs_are_unknown_without_retries(tmp_path):
    packet = ReviewPacket(
        review_id="opaque",
        question="Test?",
        claims=(PacketClaim(claim_id="x", kind="fact", text="Test", evidence_ids=("a", "b")),),
        evidence=tuple(
            PacketEvidence(evidence_id=key, title="Source", scope="unit", text="Test")
            for key in ("a", "b")
        ),
    )

    def handler(request):
        return output({"pairs": [{"claim_id": "x", "evidence_id": "a", "verdict": "supported"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = judge_packet(packet, settings(), client, tmp_path / "judge.jsonl")
    assert result.error == "incomplete_judge_pairs" and result.supported == result.judged == 0
    assert result.model_calls == 1
