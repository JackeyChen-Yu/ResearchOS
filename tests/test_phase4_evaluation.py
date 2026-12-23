import json
from shutil import copytree

import httpx
import pytest
from pydantic import HttpUrl
from test_phase2_live import output

from researchos.cli import main
from researchos.config import Settings
from researchos.contracts import Claim, Plan, Report
from researchos.evaluation.dataset import (
    Aspect,
    Corpus,
    FrozenDataset,
    Label,
    PublicTask,
    default_dataset,
    freeze,
)
from researchos.evaluation.judge import judge_packet, stratify
from researchos.evaluation.quality import (
    PRIMARY,
    Result,
    aggregate,
    evaluate,
    execute_public,
    paired,
    public_request,
)
from researchos.evaluation.scoring import (
    CitationAudit,
    PacketClaim,
    PacketEvidence,
    ReviewPacket,
    grade,
    load_usage,
)
from researchos.providers.offline import RuleAdapter
from researchos.service import execute
from researchos.tools.local import Fixture


def load_json(path):
    return json.loads(path.read_bytes())


def test_initial_plan_replay_preserves_plan_and_changes_dispatch_width(tmp_path):
    dataset = FrozenDataset.load(default_dataset())
    task = next(row for row in dataset.tasks if row.id == "dev-01")
    plan = Plan(version=1, tasks=RuleAdapter().plan(task.question))
    assert len(plan.tasks) > 1
    widths = {}
    for strategy in ("F", "A2"):
        run = execute(
            public_request(task, strategy, "offline"),
            tmp_path,
            corpus=dataset.corpus_for(task),
            initial_plan=plan,
        )
        assert run.report is not None
        assert Plan.model_validate(load_json(run.directory / "plan_versions.json")[0]) == plan
        events = run.directory.joinpath("events.jsonl").read_text().splitlines()
        first_wave = next(
            row for line in events if (row := json.loads(line))["event_type"] == "wave_dispatched"
        )
        widths[strategy] = len(first_wave["details"]["task_ids"])
    assert widths == {"F": 2, "A2": 1}


def test_frozen_paper_survives_graph_checkpoint_and_resolves_citation(tmp_path):
    paper = Fixture(
        id="p001",
        title="Example benchmark paper · Results",
        text="The experiment evaluated word alignment on two datasets.",
        tags=("alignment",),
        source_type="paper",
        canonical_url=HttpUrl("https://example.org/research/paper"),
    )
    task = PublicTask(
        id="paper-01",
        split="frozen",
        category="fact_check",
        topic_group="paper-01",
        corpus_id="paper-01",
        question="What did the word alignment experiment evaluate?",
        report_language="en",
    )
    label = Label(
        id=task.id,
        status="draft",
        aspects=(Aspect(id="datasets", patterns=("two datasets",), source_groups=((paper.id,),)),),
    )
    dataset = freeze(
        tmp_path / "dataset",
        (task,),
        (Corpus(id=task.corpus_id, documents=(paper,)),),
        (label,),
        version="test-real-paper",
        provenance="published_papers",
    )
    (attempt,) = execute_public(
        tmp_path / "runs", dataset, (task,), ("B0",), repeats=1, mode="offline"
    )
    assert attempt.error is None and attempt.directory is not None
    audit = CitationAudit.load(attempt.directory, (paper,))
    (evidence,) = audit.ledger.evidence.values()
    assert evidence.scope == "full_text"
    assert audit.origin(evidence.evidence_id) == paper.id
    assert audit.ledger.sources[evidence.source_id].canonical_url == paper.canonical_url


def test_frozen_dataset_validates_hash_split_sizes_quota_and_stratification(tmp_path):
    dataset = FrozenDataset.load(default_dataset())
    frozen = [task for task in dataset.tasks if task.split == "frozen"]
    assert dataset.manifest.split_counts == {"dev": 10, "frozen": 40}
    assert len({task.topic_group for task in dataset.tasks}) == 50
    assert {sum(case.category == task.category for case in frozen) for task in frozen} == {10}
    assert set(label.status for label in dataset.labels().values()) == {"draft"}
    sampled = stratify(frozen, 2026)
    assert len(sampled) == 8
    assert {task.category for task in frozen if task.id in sampled} == {
        task.category for task in frozen
    }
    output = tmp_path / "tampered"
    copytree(dataset.root, output)
    with (output / "public.jsonl").open("a", encoding="utf-8") as stream:
        stream.write("\n")
    with pytest.raises(ValueError, match="冻结数据校验失败"):
        FrozenDataset.load(output)


def test_blind_execution_and_all_offline_variants_use_common_evidence(tmp_path, monkeypatch):
    dataset = FrozenDataset.load(default_dataset())
    (task,) = [item for item in dataset.tasks if item.id == "dev-01"]

    def forbid_labels(_):
        raise AssertionError("candidate cannot read grading labels")

    monkeypatch.setattr(FrozenDataset, "labels", forbid_labels)
    attempts = execute_public(tmp_path, dataset, [task], PRIMARY, repeats=1, mode="offline")
    artifacts = {item.strategy: item.directory for item in attempts}
    assert all(item.directory and item.error is None for item in attempts)
    single = load_usage(artifacts["B0"] / "usage.json")
    assert single["local_tool_calls"] == 1
    agent_trace = [
        json.loads(line) for line in (artifacts["B1"] / "events.jsonl").read_text().splitlines()
    ]
    assert not any(row["node"] in ("planner", "critic", "writer") for row in agent_trace)
    assert any(row["node"] == "verify" for row in agent_trace)
    assert len(load_json(artifacts["A1"] / "plan_versions.json")) == 1
    assert load_json(artifacts["A2"] / "plan_versions.json") == load_json(
        artifacts["F"] / "plan_versions.json"
    )
    serial_trace = [
        json.loads(line) for line in (artifacts["A2"] / "events.jsonl").read_text().splitlines()
    ]
    assert all(
        len(row["details"]["task_ids"]) == 1
        for row in serial_trace
        if row["event_type"] == "wave_dispatched"
    )
    for directory in artifacts.values():
        assert not (directory / "grader_only.jsonl").exists()
    hashes = {
        load_json(directory / "manifest.json")["dataset_hash"] for directory in artifacts.values()
    }
    assert len(hashes) == 1


def test_grader_distinguishes_wrong_conclusion_forged_reference_and_correct_abstention(tmp_path):
    dataset = FrozenDataset.load(default_dataset())
    comparison = next(row for row in dataset.tasks if row.id == "dev-01")
    run = execute_public(tmp_path, dataset, [comparison], ["F"], repeats=1, mode="offline")[0]
    directory = run.directory
    report = Report.model_validate_json((directory / "report.json").read_bytes())
    label = dataset.labels()[comparison.id]
    audit = CitationAudit.load(directory, dataset.corpora[comparison.corpus_id].documents)
    usage = load_usage(directory / "usage.json")
    assert grade(comparison, label, report, audit, usage).success

    gold = report.summary_claims[0]
    wrong = gold.model_copy(update={"text": "两种方法各完成了 99/100 个，完成率一致。"})
    incorrect = report.model_copy(
        update={"summary_claims": (wrong,), "sections": (), "limitations": ()}
    )
    judged = grade(comparison, label, incorrect, audit, usage)
    assert not judged.success and judged.citation_valid == judged.citation_total == 2
    assert judged.citation_supported == 0
    forged = incorrect.model_copy(
        update={"summary_claims": (gold.model_copy(update={"evidence_ids": ("forged",)}),)}
    )
    denied = grade(comparison, label, forged, audit, usage)
    assert not denied.success and denied.citation_valid == 0 and denied.citation_total == 1
    assert "引用无法定位" in denied.failures
    negated = incorrect.model_copy(
        update={
            "summary_claims": (
                Claim(
                    claim_id="negated",
                    kind="inference",
                    text=f"并非{gold.text}",
                    evidence_ids=gold.evidence_ids,
                ),
            )
        }
    )
    assert not grade(comparison, label, negated, audit, usage).success

    missing = next(row for row in dataset.tasks if row.id == "dev-09")
    output_run = execute_public(tmp_path, dataset, [missing], ["F"], repeats=1, mode="offline")[0]
    missing_report = Report.model_validate_json((output_run.directory / "report.json").read_bytes())
    missing_audit = CitationAudit.load(
        output_run.directory, dataset.corpora[missing.corpus_id].documents
    )
    assert grade(
        missing,
        dataset.labels()[missing.id],
        missing_report,
        missing_audit,
        load_usage(output_run.directory / "usage.json"),
    ).abstained


def test_metric_unknown_values_and_paired_bootstrap_treat_repeats_as_same_question():
    def fake(task, strategy, success, repeat):
        return Result(
            task_id=task,
            category="comparison",
            strategy=strategy,
            repeat=repeat,
            label_status="draft",
            success=success,
            required=1,
            matched=("a",) if success else (),
            abstention_expected=False,
            elapsed_seconds=0.5,
            usage={"cost": None},
        )

    rows = [
        fake(str(i), strategy, strategy == "F", repeat)
        for i in range(20)
        for strategy in ("F", "A1")
        for repeat in (1, 2)
    ]
    (delta,) = paired(rows, ("F", "A1"), 1)
    assert delta.paired_tasks == 20
    assert delta.success_delta_pp == 100
    assert delta.bootstrap_95_pp == (100, 100)
    scores = {m.name: m for m in aggregate("F", [row for row in rows if row.strategy == "F"])}
    assert scores["Citation Validity"].value is None
    assert scores["Recovery Rate"].value is None
    assert scores["Known Cost"].value is None
    assert scores["Known Cost Unknown Runs"].value == 40


def test_cli_live_requires_explicit_authorization_and_preview_is_free(capsys, tmp_path):
    args = [
        "eval",
        "--suite",
        "dev",
        "--mode",
        "live",
        "--strategy",
        "B1",
        "--judge",
        "--case-id",
        "dev-01",
        "--out-dir",
        str(tmp_path),
    ]
    assert main(args) == 2
    assert "--allow-paid" in capsys.readouterr().err
    assert main([*args, "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["max_model_requests"] == 18 and plan["max_judge_requests"] == 3
    assert plan["max_external_retrieval_requests"] == 0
    assert list(tmp_path.iterdir()) == []


def test_live_frozen_single_agent_with_independent_verification_uses_only_frozen_search(tmp_path):
    dataset = FrozenDataset.load(default_dataset())
    task = next(x for x in dataset.tasks if x.id == "dev-01")
    stages = []

    def handler(request):
        assert request.url.host == "api.deepseek.com"
        payload = json.loads(request.content)
        system, user = payload["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        stages.append(role)
        context = json.loads(user["content"])
        if role == "agent" and not context["previous_queries"]:
            method = next(doc for doc in dataset.corpora[task.corpus_id].documents).tags[0]
            return output({"query": {"terms": [method]}})
        if role == "agent":
            item = context["evidence"][0]
            return output(
                {
                    "evidence_sufficient": True,
                    "draft": {
                        "summary_claims": [
                            {
                                "claim_id": "record",
                                "kind": "fact",
                                "text": item["text"],
                                "evidence_ids": [item["evidence_id"]],
                            },
                        ]
                    },
                }
            )
        assert role == "verify"
        return output(
            {"items": [{"claim_id": "record", "verdict": "supported", "reason": "模拟复核"}]}
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        count, _ = evaluate(
            tmp_path,
            dataset,
            [task],
            ["B1"],
            suite="dev",
            mode="live",
            seed=42,
            repeats=1,
            settings=Settings(
                _env_file=None,
                llm_base_url="https://api.deepseek.com",
                llm_model="deepseek-flash",
                llm_api_key="test-mock-key",
            ),
            client=client,
        )
    assert count == 1
    assert stages == ["agent", "agent", "verify"]
    result = load_jsonl(tmp_path / "per_task.jsonl")[0]
    assert result["usage"]["local_tool_calls"] == 1 and result["usage"]["external_tool_calls"] == 0
    assert result["citation_valid"] == 1


def load_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_semantic_judge_gets_no_strategy_metadata_and_detects_contradiction(tmp_path):
    packet = ReviewPacket(
        review_id="blind-01",
        question="是否有证据？",
        claims=(
            PacketClaim(claim_id="x", kind="fact", text="试验改善了结果。", evidence_ids=("a",)),
        ),
        evidence=(
            PacketEvidence(evidence_id="a", title="测试材料", scope="fixture", text="结果下降。"),
        ),
    )

    def handler(request):
        body = json.loads(request.content)
        context = json.loads(body["messages"][1]["content"])
        assert set(context) == {"question", "claims", "evidence"}
        return output({"pairs": [{"claim_id": "x", "evidence_id": "a", "verdict": "contradicted"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = judge_packet(
            packet,
            Settings(
                _env_file=None,
                llm_base_url="https://api.deepseek.com",
                llm_model="deepseek-flash",
                llm_api_key="test-mock-key",
            ),
            client,
            tmp_path / "judge.jsonl",
        )
    assert result.supported == 0 and result.judged == result.model_calls == 1


def test_connectivity_probe_tracks_drift_and_metadata_absence_without_models(tmp_path):
    from test_phase2_papers import ATOM, OPENALEX

    from researchos.evaluation.connectivity import connectivity

    root_a, root_b = tmp_path / "day-a", tmp_path / "day-b"
    root_a.mkdir()
    root_b.mkdir()
    settings = Settings(_env_file=None)

    def handler(request):
        assert request.method == "GET"
        if request.url.host == "export.arxiv.org":
            return httpx.Response(200, content=ATOM)
        assert request.url.host == "api.openalex.org"
        payload = (
            OPENALEX
            if not (root_a / "manifest.json").exists()
            else {"results": [OPENALEX["results"][0]]}
        )
        return httpx.Response(200, json=payload)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        assert connectivity(root_a, settings, client) == (2, 2)
        assert connectivity(root_b, settings, client, previous=root_a / "per_task.jsonl") == (2, 2)
    row = next(
        item
        for item in load_jsonl(root_b / "per_task.jsonl")
        if item["provider"] == "search_openalex"
    )
    assert row["removed"] == ["https://openalex.org/W99902"]
    assert row["added"] == []
    assert row["missing_abstracts"] == 0
    assert load_json(root_b / "manifest.json")["real_model_calls"] == 0


def test_fixed_baseline_missing_matched_source_is_classified_as_retrieval(tmp_path):
    dataset = FrozenDataset.load(default_dataset())
    task = next(item for item in dataset.tasks if item.id == "dev-01")
    (attempt,) = execute_public(tmp_path, dataset, [task], ["B0"], repeats=1, mode="offline")
    directory = attempt.directory
    assert directory
    result = grade(
        task,
        dataset.labels()[task.id],
        Report.model_validate_json((directory / "report.json").read_bytes()),
        CitationAudit.load(directory, dataset.corpora[task.corpus_id].documents),
        load_usage(directory / "usage.json"),
    )
    assert result.failures == ("检索缺失",)
    assert result.citation_valid == result.citation_total


def test_existing_blind_review_measures_disagreement_without_rerunning(tmp_path):
    from researchos.evaluation.quality import review_existing
    from researchos.storage import write_jsonl

    row = Result(
        task_id="v1",
        strategy="F",
        repeat=1,
        category="comparison",
        label_status="draft",
        success=True,
        required=1,
        abstention_expected=False,
        elapsed_seconds=0.01,
        usage={},
        review_id="test-blind",
    )
    write_jsonl(tmp_path / "per_task.jsonl", (row,))
    write_jsonl(
        tmp_path / "review_packets.jsonl",
        (ReviewPacket(review_id="test-blind", question="test?", claims=(), evidence=()),),
    )
    reviewed = tmp_path / "manual.jsonl"
    reviewed.write_text('{"review_id":"test-blind","success":false}\n')
    assert review_existing(tmp_path, reviewed) == {
        "reviewed": 1,
        "packets": 1,
        "rule_disagreements": 1,
        "real_model_calls": 0,
    }
