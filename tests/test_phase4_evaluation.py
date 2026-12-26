import json

import httpx
import pytest
from pydantic import HttpUrl
from test_phase2_live import output

from researchos.cli import main
from researchos.config import Settings
from researchos.contracts import Claim, Report
from researchos.evaluation.dataset import (
    Aspect,
    Corpus,
    FrozenDataset,
    Label,
    PublicTask,
    freeze,
)
from researchos.evaluation.judge import judge_packet, stratify
from researchos.evaluation.quality import (
    Result,
    aggregate,
    evaluate,
    paired,
)
from researchos.evaluation.scoring import (
    CitationAudit,
    PacketClaim,
    PacketEvidence,
    ReviewPacket,
    grade,
)
from researchos.tools.local import Fixture


def load_json(path):
    return json.loads(path.read_bytes())


@pytest.fixture
def dataset(tmp_path):
    docs = tuple(
        Fixture(
            id=f"p{i}",
            title=f"Test passage {i}",
            text=text,
            tags=(),
            source_type="paper",
            canonical_url=HttpUrl("https://example.org/test"),
        )
        for i, text in enumerate(
            ("The attention mechanism is used.", "A pooling layer.", "A classifier.")
        )
    )
    task = PublicTask(
        id="paper",
        split="frozen",
        category="fact_check",
        topic_group="paper",
        corpus_id="paper",
        question="Which mechanism?",
        report_language="en",
        max_models=9,
        max_rounds=2,
    )
    label = Label(
        id=task.id,
        status="draft",
        aspects=(
            Aspect(
                id="mechanism",
                patterns=(r"(?<!\w)attention\s+mechanism(?!\w)",),
                source_groups=(("p0",),),
            ),
        ),
    )
    return freeze(
        tmp_path / "dataset",
        (task,),
        (Corpus(id="paper", documents=docs),),
        (label,),
        version="unit-test",
        provenance="published_papers",
    )


def test_dataset_validates_source_hash_and_rejects_non_papers(dataset):
    assert stratify(dataset.tasks, 2026) == {"paper"}
    with (dataset.root / "public.jsonl").open("a") as file:
        file.write("\n")
    with pytest.raises(ValueError, match="冻结数据校验失败"):
        FrozenDataset.load(dataset.root)
    manifest = load_json(dataset.root / "manifest.json")
    manifest["provenance"] = "fictitious"
    (dataset.root / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError):
        FrozenDataset.load(dataset.root)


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
    assert scores["Known Cost"].value is None
    assert scores["Known Cost Unknown Runs"].value == 40


def test_cli_live_requires_explicit_authorization_and_preview_is_free(capsys, tmp_path, dataset):
    args = [
        "eval",
        "--suite",
        "frozen",
        "--dataset",
        str(dataset.root),
        "--mode",
        "live",
        "--strategy",
        "B1",
        "--judge",
        "--case-id",
        "paper",
        "--out-dir",
        str(tmp_path),
    ]
    assert main(args) == 2
    assert "--allow-paid" in capsys.readouterr().err
    assert main([*args, "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["max_model_requests"] == 9 and plan["max_judge_requests"] == 3
    assert plan["max_external_retrieval_requests"] == 0
    assert list(tmp_path.iterdir()) == [dataset.root]


def test_live_frozen_single_agent_with_independent_verification_uses_only_frozen_search(
    tmp_path, dataset
):
    task = dataset.tasks[0]
    stages = []

    def handler(request):
        assert request.url.host == "api.deepseek.com"
        payload = json.loads(request.content)
        system, user = payload["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        stages.append(role)
        context = json.loads(user["content"])
        if role == "agent" and not context["previous_queries"]:
            return output(
                {"query": {"terms": ["attention mechanism"], "match": "all", "limit": 10}}
            )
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
            suite="frozen",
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
    assert result["success"]
    trace = load_jsonl(tmp_path / result["trace"])
    assert (
        next(e for e in trace if e["event_type"] == "tool_started")["details"]["validated_args"][
            "limit"
        ]
        == 5
    )
    assert result["usage"]["rounds"] == 1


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
    manifest = tmp_path / "manifest.json"
    manifest.write_text('{"mode":"offline"}')
    with pytest.raises(ValueError, match="真实论文"):
        review_existing(tmp_path, reviewed)
    manifest.write_text('{"mode":"live","dataset":{"provenance":"published_papers"}}')
    assert review_existing(tmp_path, reviewed) == {
        "reviewed": 1,
        "packets": 1,
        "rule_disagreements": 1,
        "real_model_calls": 0,
    }


@pytest.mark.parametrize(
    "args",
    [
        ["--mode", "offline"],
        ["--suite", "smoke"],
        ["--suite", "memory"],
    ],
)
def test_removed_suites_cannot_start(args):
    with pytest.raises(SystemExit) as exc:
        main(["eval", *args])
    assert exc.value.code == 2


def test_live_rejects_missing_dataset_and_unpaid_run(capsys):
    assert main(["eval", "--dry-run"]) == 2
    assert "--dataset" in capsys.readouterr().err


def test_strict_and_normalized_grades_keep_citation_requirements(dataset):
    from researchos.contracts import ReportDraft
    from researchos.evidence.ledger import Ledger
    from researchos.evidence.report import references

    task = dataset.tasks[0]
    ledger = Ledger()
    docs = dataset.corpora["paper"].documents
    key, other = [ledger.register("task", doc) for doc in docs[:2]]
    audit = CitationAudit(ledger, {doc.id: doc for doc in docs})
    usage = dict(
        local_tool_calls=1,
        external_tool_calls=0,
        model_calls=3,
        token_budget_accounted=23,
        active_seconds=2,
        rounds=1,
    )

    def check(text, source=key, mode="live", stop="evidence_sufficient"):
        item = Claim(claim_id="c", text=text, kind="fact", evidence_ids=(source,))
        draft = ReportDraft(summary_claims=(item,))
        report = Report(
            title="Test",
            question=task.question,
            mode=mode,
            status="completed",
            stop_reason=stop,
            summary_claims=(item,),
            references=references(draft, ledger) if source != "forged" else (),
        )
        return grade(task, dataset.labels()[task.id], report, audit, usage)

    assert check("attention mechanism").success
    fallback = check("attention mechanism", stop="writer_failed")
    assert not fallback.normalized_success and not fallback.success and not fallback.matched
    assert fallback.retrieved == ("mechanism",)
    usage["model_calls"] = 0
    assert not check("attention mechanism").success
    usage["model_calls"] = 3
    with pytest.raises(ValueError, match="真实模型"):
        check("attention mechanism", mode="offline")
    normalized = check("Attention mechanisms")
    assert not normalized.success and normalized.normalized_success
    assert not check("No attention mechanisms").normalized_success
    assert not check("Attention mechanisms", other).normalized_success
    assert not check("Attention mechanism", "forged").normalized_success
    usage["rounds"] = 3
    assert not check("Attention mechanism").budget_ok
    usage.update(rounds=2, shared_model_calls=7)
    assert not check("Attention mechanism").budget_ok


def test_paper_queries_match_words_and_share_limit():
    from researchos.contracts import SearchArgs
    from researchos.tools.local import LocalCorpus

    corpus = LocalCorpus(
        [
            Fixture(
                id=f"p{i}",
                title="Paper",
                text="System uses working memory.",
                tags=(),
                source_type="paper",
                canonical_url=HttpUrl("https://example.org/test"),
            )
            for i in range(8)
        ]
    )
    for match in ("all", "any"):
        assert len(corpus.search(SearchArgs(terms=("working memory",), match=match, limit=10))) == 5
    assert not corpus.search(SearchArgs(terms=("missing term",), match="all"))


@pytest.mark.parametrize("budget", [7, 9])
def test_supplement_uses_last_four_slots_and_paired_prefix_is_debited_once(
    tmp_path, dataset, budget
):
    from test_phase2_live import planned_task, settings

    calls = []

    def handler(request):
        system, user = json.loads(request.content)["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        calls.append(role)
        data = json.loads(user["content"])
        if role == "planner":
            return output(
                {"version": 1, "tasks": [planned_task(f"a{i}", "search_arxiv") for i in range(5)]}
            )
        if role == "researcher":
            query = "attention" if data["task"]["id"].startswith("supplement-") else "pooling"
            reply = output(call="search_arxiv").json()
            reply["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = json.dumps(
                {"query": query}
            )
            return httpx.Response(200, json=reply)
        if role == "critic":
            evidence = data["evidence"]
            has_new = len(evidence) > 1
            return output(
                {
                    "task_id": "check",
                    "verdict": "supported" if has_new else "insufficient",
                    "support_ids": [i["evidence_id"] for i in evidence],
                    "stop_recommendation": has_new,
                    "summary": "unit test",
                    "gap": None
                    if has_new
                    else {
                        "gap_id": "missing",
                        "evidence_type": "full_text",
                        "description": "check",
                        "suggested_query": {"terms": ["attention"]},
                        "acceptance": "found",
                    },
                }
            )
        if role == "writer":
            ref = next(
                (e for e in data["evidence"] if "attention" in e["text"]), data["evidence"][0]
            )
            return output(
                {
                    "summary_claims": [
                        {
                            "claim_id": "a",
                            "kind": "fact",
                            "text": ref["text"],
                            "evidence_ids": [ref["evidence_id"]],
                        }
                    ]
                }
            )
        assert role == "verify"
        return output({"items": [{"claim_id": "a", "verdict": "supported", "reason": "test"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = evaluate(
            tmp_path,
            dataset,
            [dataset.tasks[0].model_copy(update={"max_models": budget})],
            ("A1", "F"),
            suite="frozen",
            mode="live",
            seed=2026,
            repeats=1,
            settings=settings(),
            client=client,
        )
    assert result == (2, 1)
    assert len(calls) == budget + 2 and calls.count("planner") == 1 and calls.count("critic") == 2
    full, control = load_jsonl(tmp_path / "per_task.jsonl")
    assert full["proposed"] == full["executed"] == full["added_evidence"] == 1
    assert full["initial_retrieved"] == [] and full["retrieved"] == ["mechanism"]
    assert (
        full["usage"]["model_calls"] == budget and full["usage"]["local_tool_calls"] == budget - 5
    )
    assert control["shared_from"] in full["report"]
    assert (
        control["usage"]["model_calls"] == 2
        and control["usage"]["shared_model_calls"] == budget - 4
    )
    assert control["usage"]["shared_local_tool_calls"] == budget - 6 and control["executed"] == 0
    assert control["stop_reason"] == "supplement_disabled"
    assert load_json(tmp_path / "manifest.json")["candidate_requests"] == budget + 2
    assert load_json(tmp_path / "manifest.json")["shared_prefixes"] == 1


@pytest.mark.parametrize("budget", [4, 6, 7])
def test_small_budgets_allow_a_first_search_and_skip_unverifiable_rewrites(
    tmp_path, dataset, budget
):
    from test_phase2_live import planned_task, settings

    from researchos.evaluation.quality import execute_public

    roles = []

    def handler(request):
        system, user = json.loads(request.content)["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        roles.append(role)
        data = json.loads(user["content"])
        if role == "planner":
            if budget == 7 and roles.count("planner") == 1:
                return output({"tasks": []})
            return output({"version": 1, "tasks": [planned_task("a", "search_arxiv")]})
        if role == "researcher":
            reply = output(call="search_arxiv").json()
            reply["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = (
                '{"query":"attention"}'
            )
            return httpx.Response(200, json=reply)
        ref = data["evidence"][0] if role != "verify" else None
        if role == "critic":
            return output(
                {
                    "task_id": "check",
                    "verdict": "supported",
                    "support_ids": [ref["evidence_id"]],
                    "summary": "test",
                    "stop_recommendation": True,
                }
            )
        if role == "writer":
            return output(
                {
                    "summary_claims": [
                        {
                            "claim_id": "a",
                            "kind": "fact",
                            "text": ref["text"],
                            "evidence_ids": [ref["evidence_id"]],
                        }
                    ]
                }
            )
        assert role == "verify"
        return output({"items": [{"claim_id": "a", "verdict": "insufficient", "reason": "test"}]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        full, control = execute_public(
            tmp_path,
            dataset,
            [dataset.tasks[0].model_copy(update={"max_models": budget})],
            ("F", "A1"),
            repeats=1,
            mode="live",
            settings=settings(),
            client=client,
        )
    assert roles.count("researcher") == 1 and roles.count("critic") == int(budget > 4)
    assert roles.count("writer") == roles.count("verify") == 2
    for attempt in (full, control):
        assert attempt.error is None
        assert load_json(attempt.directory / "report.json")["stop_reason"] == "model_budget"
        usage = load_json(attempt.directory / "usage.json")
        assert usage["model_calls"] + usage["shared_model_calls"] <= budget
        trace = load_jsonl(attempt.directory / "events.jsonl")
        assert any(event["event_type"] == "repair_skipped" for event in trace)
        assert not any(event["event_type"] == "supplement_result" for event in trace)


@pytest.mark.parametrize("suffix", ["}", "}}", " extra", "{}", " []"])
def test_live_review_accepts_only_one_surplus_brace(tmp_path, suffix):
    from researchos.contracts import Review
    from researchos.providers.chat import ChatClient, ModelError
    from researchos.storage import Trace

    payload = output(
        {
            "task_id": "check",
            "verdict": "insufficient",
            "stop_recommendation": True,
            "summary": "A quoted } stays intact.",
        }
    ).json()
    payload["choices"][0]["message"]["content"] += suffix

    def handler(_):
        return httpx.Response(200, json=payload)

    path = tmp_path / "events.jsonl"
    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        chat = ChatClient(
            http, "https://example.org", "test", "mock-key", 9, Trace("test", path), float("inf")
        )
        if suffix == "}":
            result = chat.structured("critic", "check", {}, Review, repair=False)
            assert result.summary == "A quoted } stays intact."
            assert load_jsonl(path)[-1]["event_type"] == "model_output_normalized"
        else:
            with pytest.raises(ModelError, match="invalid_output"):
                chat.structured("critic", "check", {}, Review, repair=False)
        assert chat.calls == 1


def test_b1_honors_round_cap_and_can_repair_truncated_final(tmp_path, dataset):
    from test_phase2_live import settings

    from researchos.evaluation.quality import execute_public

    calls = []

    def handler(request):
        payload = json.loads(request.content)
        system, user = payload["messages"]
        data = json.loads(user["content"])
        role = system["content"].split("的 ")[1].split("。")[0]
        if role == "verify":
            return output({"items": [{"claim_id": "a", "verdict": "supported", "reason": "test"}]})
        calls.append(data["search_allowed"])
        if data["search_allowed"]:
            return output(
                {"query": {"terms": [["attention", "pooling"][len(calls) - 1]], "match": "any"}}
            )
        assert payload["max_tokens"] == 3600
        if len(calls) == 3:
            reply = output().json()
            reply["choices"][0]["finish_reason"] = "length"
            return httpx.Response(200, json=reply)
        assert data["feedback"]
        item = next(e for e in data["evidence"] if "attention" in e["text"])
        return output(
            {
                "evidence_sufficient": True,
                "draft": {
                    "summary_claims": [
                        {
                            "claim_id": "a",
                            "kind": "fact",
                            "text": item["text"],
                            "evidence_ids": [item["evidence_id"]],
                        }
                    ]
                },
            }
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as http:
        (run,) = execute_public(
            tmp_path,
            dataset,
            dataset.tasks,
            ("B1",),
            mode="live",
            repeats=1,
            settings=settings(),
            client=http,
        )
    assert calls == [True, True, False, False]
    assert run.error is None and load_json(run.directory / "usage.json")["rounds"] == 2
    assert load_json(run.directory / "report.json")["status"] == "completed"
