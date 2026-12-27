import json

import pytest

from researchos.cli import main
from researchos.contracts import Claim, Request
from researchos.providers.offline import RuleAdapter
from researchos.service import run_offline
from researchos.tools.local import LocalCorpus, default_corpus

QUESTION = "甲和乙哪个更好？请检查实验条件是否一致。"


def fixtures():
    return list(LocalCorpus.load(default_corpus()).documents)


def events(run):
    return [
        json.loads(line)
        for line in (run.directory / "events.jsonl").read_text(encoding="utf-8").splitlines()
    ]


@pytest.mark.parametrize(
    ("variant", "status", "stop", "expected", "second_hits"),
    [
        ("normal", "completed", "evidence_sufficient", "方法甲高 5 个百分点", ["D3"]),
        ("missing", "partial", "no_new_strategy", "无法直接比较两种方法", []),
        ("reversed", "completed", "evidence_sufficient", "方法乙高 5 个百分点", ["D3"]),
    ],
)
def test_three_counterfactual_runs(tmp_path, variant, status, stop, expected, second_hits):
    documents = fixtures()
    if variant == "missing":
        documents.pop()
    if variant == "reversed":
        d3 = documents[2]
        documents[2] = d3.model_copy(update={"text": d3.text.replace("13 个", "15 个")})
    run = run_offline(Request(question=QUESTION), LocalCorpus(documents), tmp_path)
    assert run.report.status == status
    assert run.report.stop_reason == stop
    assert expected in run.report.summary_claims[0].text
    trace = events(run)
    assert [row["event_id"] for row in trace] == list(range(1, len(trace) + 1))
    changes = [row["details"] for row in trace if row["event_type"] == "plan_created"]
    assert [change["version"] for change in changes] == [1, 2]
    assert changes[1]["gap_id"] == "comparison-controls"
    assert {"方法乙", "环境X", "预算4", "任务集T"} <= set(changes[1]["tasks"][0]["query"]["terms"])
    commands = [row for row in trace if row["event_type"] == "tool_finished"]
    assert {
        row["task_id"]: [hit["fixture_id"] for hit in row["details"]["hits"]] for row in commands
    } == {
        "initial-1": ["D1"],
        "initial-2": ["D2"],
        "supplement-1": second_hits,
    }
    reviews = [row for row in trace if row["event_type"] == "evidence_reviewed"]
    assert "环境、工具预算、任务集不一致" in reviews[0]["public_summary"]
    snapshots = {
        row["snapshot_id"]: row["text"]
        for line in (run.directory / "snapshots.jsonl").read_text().splitlines()
        for row in (json.loads(line),)
    }
    for ref in run.report.references:
        ev = ref.evidence
        assert snapshots[ev.snapshot_id][ev.locator.start : ev.locator.end] == ev.exact_span
    if variant != "missing":
        comparison = run.report.summary_claims[0]
        resolved = {ref.evidence.evidence_id: ref.source.title for ref in run.report.references}
        assert {resolved[key].split()[1] for key in comparison.evidence_ids} == {"D1", "D3"}
        assert any("D2" in ref.source.title for ref in run.report.references)
        assert "统计显著性" in run.report.limitations[0].text
    assert (run.directory / "report.md").is_file()
    usage = json.loads((run.directory / "usage.json").read_text())
    assert usage["local_tool_calls"] == 3
    assert usage["model_calls"] == usage["external_tool_calls"] == 0
    assert usage["cost"] is None


@pytest.mark.parametrize(
    ("tools", "rounds", "reason"), [(1, 3, "tool_budget"), (18, 1, "round_limit")]
)
def test_budget_and_round_limits(tmp_path, tools, rounds, reason):
    request = Request(question=QUESTION, max_tools=tools, max_rounds=rounds)
    run = run_offline(request, LocalCorpus(fixtures()), tmp_path)
    trace = events(run)
    assert sum(row["event_type"] == "tool_finished" for row in trace) == min(tools, 2)
    assert sum(row["event_type"] == "plan_created" for row in trace) == 1
    assert run.report.stop_reason == reason
    assert run.report.status == "partial"


def test_empty_corpus_and_out_of_scope_question(tmp_path):
    for question, corpus in (
        (QUESTION, LocalCorpus([])),
        ("比较 ReAct 和 Reflexion", LocalCorpus(fixtures())),
    ):
        run = run_offline(Request(question=question), corpus, tmp_path)
        assert run.report.status == "insufficient_evidence"
        assert run.report.stop_reason == "insufficient_evidence"
        assert run.report.references == ()
        assert sum(row["event_type"] == "plan_created" for row in events(run)) == 1


def test_s04_same_setting_conflict_preserves_both_sources(tmp_path):
    documents = fixtures()
    d3 = documents[-1]
    variant = d3.model_copy(
        update={
            "id": "D4",
            "title": "虚构材料 D4 · 另一份复测",
            "text": d3.text.replace("13 个", "18 个"),
        }
    )
    run = run_offline(Request(question=QUESTION), LocalCorpus([*documents, variant]), tmp_path)
    conflicts = [
        row["details"]
        for row in events(run)
        if row["event_type"] == "evidence_reviewed" and row["details"]["verdict"] == "conflict"
    ]
    assert len(conflicts) == 1
    review = conflicts[0]
    assert review["support_ids"] and review["counter_ids"]
    cited = {ref.evidence.evidence_id for ref in run.report.references}
    assert set(review["support_ids"] + review["counter_ids"]) <= cited
    assert "无法直接比较" in run.report.summary_claims[0].text
    assert run.report.status == "partial"


@pytest.mark.parametrize("persist", [False, True])
def test_s05_invalid_writer_output_retries_once_and_degrades(tmp_path, persist):
    class InvalidFirstDraft(RuleAdapter):
        def write(self, question, evidence, review, feedback=()):
            draft = super().write(question, evidence, review, feedback)
            if feedback and not persist:
                return draft
            return draft.model_copy(
                update={
                    "summary_claims": (
                        *draft.summary_claims,
                        Claim(
                            claim_id="invalid",
                            text="虚构事实",
                            kind="fact",
                            evidence_ids=("unknown",),
                        ),
                    ),
                }
            )

    run = run_offline(
        Request(question=QUESTION), LocalCorpus(fixtures()), tmp_path, InvalidFirstDraft()
    )
    assert sum(row["event_type"] == "report_drafted" for row in events(run)) == 2
    assert all(claim.claim_id != "invalid" for claim in run.report.summary_claims)
    assert run.report.dropped_claims == int(persist)
    assert run.report.status == ("partial" if persist else "completed")


def test_cli_run_then_inspect(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["run", "--mode", "offline", "--question", QUESTION]) == 0
    run = json.loads(capsys.readouterr().out)
    assert run["status"] == "completed"
    assert main(["inspect", "--run-id", run["run_id"]]) == 0
    inspected = json.loads(capsys.readouterr().out)
    assert inspected["run_id"] == run["run_id"]
    assert inspected["model"] is None
    assert main(["inspect", "--run-id", "../"]) == 2


def test_active_deadline_skips_calls(tmp_path, monkeypatch):
    from researchos.graph.workflow import Workflow

    monkeypatch.setattr(Workflow, "time_left", lambda self, state: 0.0)
    run = run_offline(Request(question=QUESTION), LocalCorpus(fixtures()), tmp_path)
    trace = events(run)
    assert not any(row["event_type"] == "tool_started" for row in trace)
    assert [row["public_summary"] for row in trace if row["event_type"] == "task_skipped"] == [
        "time_budget",
        "time_budget",
    ]
    assert run.report.status == "insufficient_evidence"


def test_offline_graph_disables_remote_tracing_even_with_ambient_config(tmp_path, monkeypatch):
    from langsmith import get_tracing_context

    class VerifyTracingContext(RuleAdapter):
        def plan(self, question):
            assert get_tracing_context()["enabled"] is False
            return super().plan(question)

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    run = run_offline(
        Request(question=QUESTION), LocalCorpus(fixtures()), tmp_path, VerifyTracingContext()
    )
    assert run.report.status == "completed"
