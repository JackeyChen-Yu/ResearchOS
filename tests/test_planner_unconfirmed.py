"""Temporary graph runs only. Count actual MockTransport requests, including after restart."""

import json
from pathlib import Path

import httpx
import pytest
from httpx import Client
from test_pdf_launch import prepared as prepared
from test_pdf_research import model_contract
from test_phase2_live import output, planned_task, settings
from test_phase4_evaluation import dataset as dataset
from test_verify_unconfirmed import setup_run

from researchos import service
from researchos.contracts import Request
from researchos.evaluation.progress import batch_status
from researchos.evaluation.quality import evaluate, load_review_archive
from researchos.evaluation.recover import recover_archive
from researchos.graph import workflow
from researchos.persistence.run import RunStore
from researchos.providers.chat import ChatClient


def role(request):
    return json.loads(request.content)["messages"][0]["content"].split("的 ")[1].split("。")[0]


def timeout(roles, *, repair=False):
    def respond(request):
        roles.append(role(request))
        assert roles[-1] == "planner"
        if repair and len(roles) == 1:
            return output({})
        raise httpx.ReadTimeout("uncertain", request=request)

    return respond


def critic_timeout(roles, *, supplement=False, repair=False, empty=False):
    contract = model_contract(roles, supplement=supplement)

    def respond(req):
        if role(req) == "planner" and empty:
            roles.append("planner")
            return output({"queries": [{"objective": "absent", "terms": ["missingword"]}]})
        if role(req) == "critic" and roles.count("critic") >= int(supplement):
            roles.append("critic")
            if repair and roles.count("critic") == 1:
                return output({})
            raise httpx.ReadTimeout("uncertain", request=req)
        assert role(req) in ("planner", "critic")
        return contract(req)

    return respond


def stopped(run, calls, *, local=0, evidence=False):
    reason = "critic_unconfirmed" if local else "planner_unconfirmed"
    assert run.report.stop_reason == reason
    assert run.report.status == ("partial" if evidence else "insufficient_evidence")
    assert bool(run.report.references) == evidence and not run.report.comparison
    assert "未确认" in run.report.limitations[0].text
    usage = json.loads((run.directory / "usage.json").read_bytes())
    assert usage["model_calls"] == calls
    assert usage["unknown_operations"] == usage["model_calls_without_usage"] == 1
    assert usage["input_tokens"] is usage["output_tokens"] is None
    assert usage["local_tool_calls"] == local and usage["external_tool_calls"] == 0
    events = [
        json.loads(line) for line in (run.directory / "events.jsonl").read_bytes().splitlines()
    ]
    assert sum(e["event_type"] == reason for e in events) == 1
    return {e["event_type"] for e in events}


@pytest.mark.parametrize(("multi", "repair"), [(False, False), (True, True)])
def test_unconfirmed_initial_or_repaired_plan_skips_all_followup_work(tmp_path, multi, repair):
    request, config, corpus = setup_run(tmp_path, multi=multi, approval=True)
    roles = []
    with Client(transport=httpx.MockTransport(timeout(roles, repair=repair))) as client:
        run = service.execute(
            request, tmp_path / "runs", settings=config, client=client, corpus=corpus
        )
    assert roles == ["planner"] * (2 if repair else 1)
    events = stopped(run, len(roles))
    assert "task_skipped" in events
    assert events.isdisjoint(
        {
            "wave_dispatched",
            "worker_started",
            "evidence_reviewed",
            "approval_requested",
            "citations_checked",
            "report_drafted",
            "semantic_reviewed",
        }
    )
    assert (run.directory / "reviews.jsonl").read_bytes() == b""
    trace = json.loads((run.directory / "retrieval.json").read_bytes())
    assert not trace["drafts"] and not trace["searches"] and not trace["published_ids"]


def test_online_plan_timeout_does_not_trigger_researcher_or_external_search(tmp_path):
    roles = []
    with Client(transport=httpx.MockTransport(timeout(roles))) as client:
        run = service.run_online(
            Request(question="Example", mode="live"), settings(), tmp_path, client
        )
    assert roles == ["planner"]
    stopped(run, 1)


@pytest.mark.parametrize("stage", ["planner", "critic"])
def test_pending_stage_cannot_be_replayed_with_a_changed_schema(tmp_path, monkeypatch, stage):
    request, config, corpus = setup_run(tmp_path)
    root = tmp_path / "runs"
    roles = []

    def interrupt(req):
        if role(req) != stage:
            return model_contract(roles)(req)
        roles.append(role(req))
        raise RuntimeError("interrupted")

    with Client(transport=httpx.MockTransport(interrupt)) as client:
        with pytest.raises(RuntimeError, match="interrupted"):
            service.execute(request, root, settings=config, client=client, corpus=corpus)
        (run,) = root.iterdir()
        monkeypatch.setattr(ChatClient, "data", lambda *_: pytest.fail("unknown request rebuilt"))
        result = service.resume_run(run.name, root, config, client=client)
        assert service.resume_run(run.name, root, config, client=client).report == result.report
    assert roles == (["planner"] if stage == "planner" else ["planner", "critic"])
    stopped(result, len(roles), local=int(stage == "critic"), evidence=stage == "critic")


@pytest.mark.parametrize("scenario", ["empty", "first", "repair", "supplement"])
def test_unconfirmed_critic_keeps_source_excerpts_but_never_writes(tmp_path, scenario):
    request, config, corpus = setup_run(tmp_path, multi=True)
    roles = []
    empty = scenario == "empty"
    supplement = scenario == "supplement"
    respond = critic_timeout(roles, repair=scenario == "repair", supplement=supplement, empty=empty)
    with Client(transport=httpx.MockTransport(respond)) as client:
        run = service.execute(
            request, tmp_path / "runs", settings=config, client=client, corpus=corpus
        )
    assert roles == ["planner", "critic"] + (
        ["critic"] if scenario in ("repair", "supplement") else []
    )
    events = stopped(run, len(roles), local=1 + supplement, evidence=not empty)
    assert events.isdisjoint({"report_drafted", "semantic_reviewed", "citations_checked"})
    assert "未执行模型写作" in run.report.limitations[0].text
    trace = json.loads((run.directory / "retrieval.json").read_bytes())
    assert len(trace["searches"]) == 1 + supplement
    assert not trace["drafts"] and not trace["published_ids"]
    if not empty:
        assert len(run.report.references) >= 2
        assert all(r.evidence.locator.page for r in run.report.references)
        ledger = [
            json.loads(line)
            for line in (run.directory / "evidence.jsonl").read_bytes().splitlines()
        ]
        assert {r.evidence.evidence_id for r in run.report.references} == {
            e["evidence_id"] for e in ledger
        }
        assert all("原文摘录" in claim.text for claim in run.report.sections[0].claims)


def test_legacy_pending_writer_after_uncertain_critic_is_rerouted(tmp_path, monkeypatch):
    request, config, corpus = setup_run(tmp_path)
    root, roles = tmp_path / "runs", []

    def old_result(*_):
        return {"reviews": (), "stop_reason": "review_failed"}

    def before_writer(*_):
        raise RuntimeError("queued")

    with (
        monkeypatch.context() as patch,
        Client(transport=httpx.MockTransport(critic_timeout(roles))) as client,
    ):
        patch.setattr(workflow.Workflow, "stop_before_writing", old_result)
        patch.setattr(workflow.Workflow, "writer", before_writer)
        with pytest.raises(RuntimeError, match="queued"):
            service.execute(request, root, settings=config, client=client, corpus=corpus)
    (path,) = root.iterdir()
    with Client(transport=httpx.MockTransport(lambda _: pytest.fail("new request"))) as client:
        result = service.resume_run(path.name, root, config, client=client)
    assert roles == ["planner", "critic"]
    stopped(result, len(roles), local=1, evidence=True)


def test_confirmed_critic_http_failure_preserves_existing_fallback(tmp_path):
    request, config, corpus = setup_run(tmp_path)
    roles = []
    contract = model_contract(roles)

    def denied(req):
        if role(req) == "critic":
            roles.append("critic")
            return httpx.Response(401)
        return contract(req)

    with Client(transport=httpx.MockTransport(denied)) as client:
        run = service.execute(
            request, tmp_path / "runs", settings=config, client=client, corpus=corpus
        )
    assert roles == ["planner", "critic", "writer", "verify"]
    assert run.report.stop_reason == "review_failed" and run.report.references


@pytest.mark.parametrize("approval", [True, False])
def test_preexisting_queued_writer_or_approval_is_stopped_on_resume(
    tmp_path, monkeypatch, approval
):
    request, config, corpus = setup_run(tmp_path, approval=approval)
    root = tmp_path / "runs"
    roles = []
    contract = model_contract(roles, supplement=True)

    def old_run(req):
        if role(req) == "planner":
            return timeout(roles)(req)
        assert role(req) == "critic"
        if approval:
            return contract(req)
        roles.append("critic")
        return output(
            dict(task_id="check", verdict="insufficient", stop_recommendation=True, summary="no")
        )

    def interrupted(*_):
        raise RuntimeError("queued")

    with monkeypatch.context() as patch, Client(transport=httpx.MockTransport(old_run)) as client:
        patch.setattr(workflow, "unconfirmed_plan", lambda _: False)
        patch.setattr(workflow.Workflow, "writer", interrupted)
        if approval:
            run = service.execute(request, root, settings=config, client=client, corpus=corpus)
            assert run.report is None
        else:
            with pytest.raises(RuntimeError, match="queued"):
                service.execute(request, root, settings=config, client=client, corpus=corpus)
    (path,) = root.iterdir()
    with Client(transport=httpx.MockTransport(lambda _: pytest.fail("new request"))) as client:
        result = service.resume_run(
            path.name, root, config, decision="approve" if approval else None, client=client
        )
    assert roles == ["planner", "critic"]
    assert "approval_resolved" not in stopped(result, len(roles))


def test_empty_search_after_a_valid_plan_can_still_supplement(tmp_path):
    request, config, corpus = setup_run(tmp_path)
    roles = []
    respond = model_contract(roles, supplement=True)

    def miss_first(req):
        if role(req) == "planner":
            return output({"queries": [{"objective": "missing", "terms": ["missingword"]}]})
        return respond(req)

    with Client(transport=httpx.MockTransport(miss_first)) as client:
        run = service.execute(
            request, tmp_path / "runs", settings=config, client=client, corpus=corpus
        )
    assert run.report.status == "completed" and run.report.references
    assert roles == ["critic", "critic", "writer", "verify"]


@pytest.mark.parametrize(
    ("stage", "legacy", "peer"),
    [
        ("planner", False, False),
        ("researcher", False, False),
        ("researcher", False, True),
        ("researcher", True, True),
        ("critic", False, False),
        ("critic", True, False),
    ],
)
def test_frozen_prefix_debits_paired_branch_without_invoking_review_or_judge(
    tmp_path, dataset, stage, legacy, peer, monkeypatch
):
    roles = []
    if legacy:
        save = RunStore.put

        def old_prefix(self, key, value):
            if key == "first_round":
                if stage == "researcher":
                    value = {**value, "review_error": None}
                    value["results"]["b"]["reason"] = "unknown_operation"
                else:
                    value = {**value, "review_error": "review_failed"}
            save(self, key, value)

        monkeypatch.setattr(RunStore, "put", old_prefix)

    def respond(req):
        roles.append(role(req))
        if roles[-1] == stage and roles.count(stage) == 1 + peer:
            raise httpx.ReadTimeout("uncertain", request=req)
        if roles[-1] == "planner":
            tasks = [planned_task("a", "search_arxiv")]
            if peer:
                tasks.append(planned_task("b", "search_arxiv", ["a"]))
            return output({"version": 1, "tasks": tasks})
        assert roles[-1] == "researcher"
        reply = output(call="search_arxiv").json()
        reply["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = json.dumps(
            {"query": "attention"}
        )
        return httpx.Response(200, json=reply)

    with Client(transport=httpx.MockTransport(respond)) as client:
        assert evaluate(
            tmp_path,
            dataset,
            dataset.tasks,
            ("A1", "F"),
            suite="frozen",
            mode="live",
            seed=2026,
            repeats=1,
            settings=settings(),
            client=client,
            judge=True,
        ) == (2, 0)
    order = ["planner", "researcher", "critic"]
    assert roles == order[: order.index(stage) + 1] + (["researcher"] if peer else [])
    manifest, (full, control), packets = load_review_archive(tmp_path)
    assert manifest["system_errors"] == 0 and manifest["candidate_requests"] == len(roles)
    assert control.shared_from in full.report and control.usage["model_calls"] == 0
    assert control.usage["shared_model_calls"] == full.usage["model_calls"] == len(roles)
    assert (
        control.usage["shared_model_calls_without_usage"] == full.usage["unknown_operations"] == 1
    )
    assert len(packets) == 2 and all(not p.evidence and not p.claims for p in packets)
    searched = stage == "critic" or peer
    assert (
        control.usage["shared_local_tool_calls"] == full.usage["local_tool_calls"] == int(searched)
    )
    for row in (full, control):
        assert row.stop_reason == f"{stage}_unconfirmed"
        assert row.failures == (
            {
                "planner": "规划请求未确认",
                "researcher": "检索工具选择请求未确认",
                "critic": "证据审查请求未确认",
            }[stage],
        )
        assert row.retrieved == (("mechanism",) if searched else ())
        assert not row.facts and not row.matched and not row.citation_total
        assert not row.answer_available and not row.abstained and not row.writer_failed
        assert not row.semantic_calls and not row.normalized_success
    assert batch_status(tmp_path)["shared_prefix_requests"] == len(roles)
    for line in (tmp_path / "retrieval.jsonl").read_bytes().splitlines():
        expected = f"{stage}_unconfirmed" if searched else "not_searched"
        assert json.loads(line)["outcomes"] == {"p0": expected}
    (tmp_path / "manifest.json").unlink()
    assert recover_archive(tmp_path, dataset.root, dry_run=True)["missing_before_export"] == 1


@pytest.mark.parametrize("stage", ["researcher", "critic"])
def test_later_unconfirmed_request_does_not_replace_the_valid_shared_first_round(
    tmp_path, dataset, stage
):
    roles = []

    def respond(req):
        roles.append(role(req))
        data = json.loads(json.loads(req.content)["messages"][1]["content"])
        if roles[-1] == "planner":
            return output({"version": 1, "tasks": [planned_task("a", "search_arxiv")]})
        if roles[-1] == "researcher":
            if stage == "researcher" and roles.count("researcher") == 2:
                raise httpx.ReadTimeout("uncertain", request=req)
            term = "attention" if roles.count("researcher") == 1 else "pooling"
            reply = output(call="search_arxiv").json()
            reply["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = json.dumps(
                {"query": term}
            )
            return httpx.Response(200, json=reply)
        if roles[-1] == "critic":
            if roles.count("critic") == 2:
                raise httpx.ReadTimeout("uncertain", request=req)
            return output(
                {
                    "task_id": "check",
                    "verdict": "insufficient",
                    "stop_recommendation": False,
                    "summary": "first round",
                    "gap": {
                        "gap_id": "missing",
                        "evidence_type": "full_text",
                        "description": "pooling",
                        "suggested_query": {"terms": ["pooling"]},
                        "acceptance": "found",
                    },
                }
            )
        if roles[-1] == "writer":
            (ref,) = data["evidence"]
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
        assert roles[-1] == "verify"
        return output({"items": [{"claim_id": "a", "verdict": "supported", "reason": "test"}]})

    with Client(transport=httpx.MockTransport(respond)) as client:
        assert evaluate(
            tmp_path,
            dataset,
            dataset.tasks,
            ("F", "A1"),
            suite="frozen",
            mode="live",
            seed=2026,
            repeats=1,
            settings=settings(),
            client=client,
        ) == (2, 1)
    first = ["planner", "researcher", "critic", "researcher"] + (
        ["critic"] if stage == "critic" else []
    )
    assert roles == [*first, "writer", "verify"]
    _, (full, control), _ = load_review_archive(tmp_path)
    assert full.stop_reason == f"{stage}_unconfirmed" and full.usage["model_calls"] == len(first)
    assert full.proposed == 1 and full.executed == int(stage == "critic")
    assert not full.answer_available and full.retrieved == ("mechanism",)
    assert control.success and control.stop_reason == "supplement_disabled"
    assert control.usage["shared_model_calls"] == 3 and control.usage["model_calls"] == 2
    assert control.usage["shared_model_calls_without_usage"] == 0


@pytest.mark.parametrize("stage", ["planner", "critic"])
def test_pdf_export_recovery_keeps_unconfirmed_stage_distinct_from_publication(
    prepared, monkeypatch, stage
):
    import recover_pdf_export as recovery
    import review_pdf_run as audit

    tool, case, paths, config, out, plan, _ = prepared
    case = case.model_copy(update={"purpose": "regression"})
    tool.run_case(case, paths, config, out, paid=False, write_plan=plan)
    roles = []
    handler = timeout(roles) if stage == "planner" else critic_timeout(roles)
    with monkeypatch.context() as patch:
        patch.setattr(
            tool.httpx,
            "Client",
            lambda **kw: Client(transport=httpx.MockTransport(handler), **kw),
        )

        def disk_full(*_):
            raise OSError("disk full")

        patch.setattr(service, "export", disk_full)
        with pytest.raises(OSError, match="disk full"):
            tool.run_case(case, paths, config, out, paid=True, plan=plan)
    (db,) = out.glob("*/*/run.sqlite3")
    run = Path(db.parent)
    assert recovery.recover(run, case, paths, plan=plan, apply=True)["new_model_requests"] == 0
    result = audit.audit_run(case, paths, run, plan=plan)
    assert roles == (["planner"] if stage == "planner" else ["planner", "critic"])
    assert result["unknown_operations"] == 1 and result["model_calls"] == len(roles)
    assert result["publication_status"] == result["stop_reason"] == f"{stage}_unconfirmed"
    assert result["context_status"] == result["stop_reason"]
    assert result["citation_total"] is None and result["selected_windows"] is None
    assert not result["audit_complete"] and result["budget_ok"] is None
    assert result["writer_failed"] is None and result["launch_status"] == "verified"
