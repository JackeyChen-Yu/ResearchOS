"""Synthetic contract invariants only. Never run a graph or read any benchmark data."""

import json
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace

import pytest

from researchos.evaluation.batch import digest_json, preview, save_plan
from researchos.evaluation.dataset import Aspect, Corpus, FrozenDataset, Label, PublicTask, freeze
from researchos.tools.local import Fixture


@pytest.fixture
def api(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    return SimpleNamespace(
        spec=import_module("agent_protocol"),
        cli=import_module("research_agent"),
        rates=import_module("agent_scorecard"),
    )


def test_schema_and_design_never_trigger_scenarios_or_data_loading(api, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("Not a schema operation")

    monkeypatch.setattr(FrozenDataset, "load", forbidden)
    driver = import_module("agent_benchmark")
    for name in ("live", "historical", "scenarios"):
        monkeypatch.setattr(driver, name, forbidden)
    assert api.cli.main(["describe"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["execution_authorized"] is False
    assert doc["inspection_model_requests"] == 0
    assert doc["design"]["primary"] in doc["rate_metrics"]["answer"]
    assert doc["pairing"]["resampling_unit"] == "paper_group"
    dev, held = (doc["generation_limits"][key] for key in ("m9-dev", "m9-holdout"))
    assert (dev["attempts"], dev["max_model_requests"]) == (240, 2160)
    assert (held["attempts"], held["max_model_requests"]) == (168, 1512)
    assert dev["max_estimated_tokens"] == 28_800_000
    for kind in ("protocol", "attempt", "registration"):
        assert api.cli.main(["schema", kind]) == 0
        assert json.loads(capsys.readouterr().out)["additionalProperties"] is False
    for args in ([], ["run"], ["export", "--allow-paid"], ["describe", "--models"]):
        with pytest.raises(SystemExit) as error:
            api.cli.main(args)
        assert error.value.code == 2


def test_standard_controls_exclude_cherry_picked_arms_and_other_budgets(api):
    spec = api.spec.protocol()
    cohort = spec.suites["m9-dev"]
    batch = {
        **spec.envelope("m9-dev"),
        "dataset": cohort.dataset,
        "mode": "live",
        "suite": "frozen",
        "scoring_version": spec.scoring,
        "seed": spec.seed,
        "repeats": 3,
        "judge_enabled": False,
        "temperature": 0,
        "passage_limit": 5,
        "categories": cohort.categories,
        "strategies": spec.arms[::-1],
    }
    api.spec.check_controls(spec, "m9-dev", batch)
    for bad in (
        {"tasks": 19},
        {"split_tasks": 21},
        {"strategies": ["F", "A1", "B1", "B1"]},
        {"seed": True},
        {"repeats": 2},
        {"temperature": False},
        {"judge_enabled": 0},
        {"scoring_version": "phase11-v3"},
        {"max_external_retrieval_requests": 1},
        {"passage_limit": 6},
    ):
        with pytest.raises(ValueError):
            api.spec.check_controls(spec, "m9-dev", batch | bad)
    with pytest.raises(ValueError):
        api.spec.check_controls(spec, "m9-holdout", batch)


@pytest.fixture
def registration(api):
    # Small contract fixture. No model answers, real labels or published task files.
    raw = api.spec.protocol().model_dump()
    raw["suites"]["m9-dev"]["categories"] = {"fact_check": 1, "synthesis": 1}
    return api.spec.Registration(
        protocol=api.spec.Protocol.model_validate(raw),
        suite="m9-dev",
        batch_sha256="a" * 64,
        dataset_sha256="b" * 64,
        endpoint_sha256="c" * 64,
        model_sha256="d" * 64,
        prompt_version="synthetic",
        retrieval="baseline",
        inference_sha256=None,
        cases=[
            api.spec.Case(task="qasper-01", category="fact_check", paper_group=1),
            api.spec.Case(task="qasper-02", category="synthesis", paper_group=2),
        ],
    )


def test_registration_binds_native_preview_without_opening_answer_labels(
    api, registration, tmp_path, monkeypatch
):
    spec = registration.protocol
    root = tmp_path / "synthetic"
    tasks, corpora, labels = [], [], []
    for case in registration.cases:
        tasks.append(
            PublicTask(
                id=case.task,
                topic_group=case.task,
                corpus_id=case.task,
                split="frozen",
                category=case.category,
                question="Synthetic question",
                **spec.limits.model_dump(),
            )
        )
        doc = Fixture(
            id=case.task,
            title="Synthetic document",
            text=f"Fixture for {case.task}",
            tags=(),
            source_type="paper",
            canonical_url=f"https://example.invalid/{case.task}",
        )
        corpora.append(Corpus(id=case.task, documents=(doc,)))
        aspect = Aspect(id="a", patterns=("private-grading-pattern",))
        labels.append(Label(id=case.task, status="draft", aspects=(aspect,)))
    data = freeze(
        root,
        tuple(tasks),
        tuple(corpora),
        tuple(labels),
        version=spec.suites["m9-dev"].dataset,
    )
    monkeypatch.setattr(api.spec, "protocol", lambda: spec)
    monkeypatch.setattr(api.cli, "protocol", lambda: spec)
    pins = import_module("build_qasper_holdout")
    monkeypatch.setattr(pins, "LEGACY_SHA256", data.manifest.sha256)
    monkeypatch.setattr(FrozenDataset, "labels", lambda _: pytest.fail("Opened grading data"))
    plan = preview(
        data,
        data.tasks,
        spec.arms,
        suite="frozen",
        seed=spec.seed,
        repeats=spec.repeats,
        retrieval="baseline",
        settings=None,
        judge=False,
    )
    plan.pop("batch_sha256")
    plan.update(
        model="synthetic",
        model_sha256=sha256(b"synthetic").hexdigest(),
        endpoint_sha256="a" * 64,
    )
    plan["batch_sha256"] = digest_json(plan)
    budget = tmp_path / "batch.json"
    save_plan(budget, plan)
    target = tmp_path / "registration.json"
    args = [
        "register",
        "--suite",
        "m9-dev",
        "--dataset",
        str(root),
        "--budget",
        str(budget),
        "--output",
        str(target),
    ]
    assert api.cli.main(args) == 0
    assert api.cli.main(args) == 2  # Never overwrite an existing registration.
    assert "private-grading-pattern" not in target.read_text(encoding="utf-8")
    assert api.cli.bind_archive(target, root, tmp_path).cases == registration.cases
    with pytest.raises(ValueError, match="摘要"):
        api.spec.register(root, "m9-dev", plan | {"endpoint_sha256": "b" * 64})


def test_registration_refuses_tampering_and_relabelled_cases(api, registration):
    current = api.cli.registration_record(registration)
    assert api.spec.RegistrationFile.model_validate(current).registration == registration
    for bad in ({"execution_authorized": True}, {"registration_sha256": "f" * 64}):
        with pytest.raises(ValueError):
            api.spec.RegistrationFile.model_validate(current | bad)
    for field, value in (("paper_group", 1), ("task", "qasper-holdout-02")):
        changed = registration.model_dump()
        changed["cases"][1][field] = value
        with pytest.raises(ValueError):
            api.spec.Registration.model_validate(changed)


def test_holdout_cannot_inherit_development_approval(api, registration, tmp_path):
    audit = api.cli.inspection(registration, tmp_path, tmp_path, None, None)
    assert audit == {"scope": "development", "label_review_checked": False}
    held = registration.model_copy(update={"suite": "m9-holdout"})
    with pytest.raises(ValueError, match="独立集"):
        api.cli.inspection(held, tmp_path, tmp_path, None, None)


@pytest.fixture
def records(registration):
    return [
        {
            **case.model_dump(),
            "strategy": arm,
            "repeat": repeat,
            "strict": False,
            "normalized": False,
            "failures": ["状态错误"],
            "answer_available": False,
            "errors": True,
            "timeout": False,
            "budget_status": "unknown",
            "trajectory_status": "missing",
            "matched": 0,
            "required": 1,
            "retrieved": 0,
            "rates": {},
            "evidence_complete": None,
            "completed": None,
            "planned": None,
            "nonempty": None,
            "searches": None,
            "model_calls": None,
            "shared_model_calls": 0,
            "judge_calls": 0,
            "unknown_usage": True,
            "input_tokens": None,
            "output_tokens": None,
            "seconds": 1.25,
            "trajectory": [],
            "raw_prompt": "PRIVATE",
        }
        for case in registration.cases
        for arm in registration.protocol.arms
        for repeat in range(1, 4)
    ]


def test_cross_product_is_an_exact_join_and_projection(api, registration, records):
    rows = api.rates.project(registration, records[::-1])
    assert len(rows) == 24
    assert rows[0].task == "qasper-01" and rows[0].strategy == "F"
    assert all("PRIVATE" not in item.model_dump_json() for item in rows)
    for changed in (
        records[:-1],
        [*records[:-1], records[0]],
        [records[0] | {"repeat": True}, *records[1:]],
        [records[0] | {"repeat": 4}, *records[1:]],
        [records[0] | {"category": "synthesis"}, *records[1:]],
        [records[0] | {"judge_calls": 1}, *records[1:]],
    ):
        with pytest.raises(ValueError):
            api.rates.project(registration, changed)


def test_missingness_and_citation_denominators(api, registration, records):
    records[0].update(
        errors=False,
        answer_available=True,
        failures=["综合不足"],
        evidence_complete=False,
        rates={
            "candidate_recall": (3, 4),
            "returned_recall": (2, 4),
            "citation_validity": (4, 5),
        },
        supported=1,
        judged=2,
        executed=1,
        gained=0,
    )
    rows = api.rates.project(registration, records)
    board = {"attempts": 6, "strict": 0, "p50": 1.25, "p95": 1.25, "reliability": {}}
    counts = {item.name: item for item in api.rates.metrics("F", rows, board)}
    assert counts["strict_success"].denominator == 6
    assert counts["complete_evidence"].denominator == 1
    assert counts["returned_recall"].value == 0.5
    assert counts["citation_validity"].value == 0.8
    assert counts["rule_coverage_of_valid"].value == 0.5
    assert counts["support_when_judged"].value == 0.5
    assert counts["gain_given_supplement"].value == 0
    assert counts["shared_model_calls"].value == 0
    assert counts["model_calls"].value is None
    assert counts["input_tokens"].value is None
    assert counts["completed_tasks"].value is None
    records[0]["rates"]["returned_recall"] = (4, 4)
    with pytest.raises(ValueError):
        api.rates.project(registration, records)


def test_export_preserves_failed_attempts_and_checks_every_file(
    api, registration, records, tmp_path
):
    driver = import_module("agent_benchmark")
    for row in records:
        row.pop("raw_prompt")
    groups = {case.task: case.paper_group for case in registration.cases}
    group = driver.compare(records, groups, 3, registration.protocol.seed)
    group["batch"] = {"batch_sha256": registration.batch_sha256}
    group["status"] = {
        "state": "exported",
        "report_hash_status": "matched",
        "recorded_score_digests": len(records),
        "judge_requests": 0,
    }
    audit = api.cli.inspection(registration, tmp_path, tmp_path, None, None)
    held = registration.model_copy(update={"suite": "m9-holdout"})
    with pytest.raises(ValueError, match="复核凭据"):
        api.cli.bundle(held, group, audit, "e" * 64)
    with pytest.raises(ValueError, match="复核凭据"):
        api.cli.bundle(held, group, {"scope": "holdout", "label_review_checked": True}, "e" * 64)
    files = api.cli.bundle(registration, group, audit, "e" * 64)
    assert api.cli.bundle(registration, group, audit, "e" * 64) == files
    assert registration.fingerprint() in files["index.html"]
    assert len(files["attempts.jsonl"].splitlines()) == 24
    assert "N/A" in files["metrics.csv"]
    pairs = json.loads(files["scorecard.json"])["pairing"]["comparisons"]
    assert pairs["A1"]["bootstrap_status"] == "insufficient_groups"
    assert pairs["B0"]["bootstrap_95_pp"] is None
    folder = api.cli.publish(files, tmp_path)
    api.cli.verify(files, folder)
    (folder / "metrics.csv").write_text("", encoding="utf-8")
    with pytest.raises(ValueError):
        api.cli.verify(files, folder)
