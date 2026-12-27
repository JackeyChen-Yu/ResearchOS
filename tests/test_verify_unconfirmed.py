"""Real checkpointed workflows with synthetic PDFs and a local mock transport."""

import json

import httpx
import pytest
from test_pdf_research import model_contract, pdf
from test_phase2_live import settings

from researchos.contracts import Request
from researchos.graph.workflow import Workflow
from researchos.persistence.library import Library
from researchos.service import cancel_run, execute, read_manifest, resume_run


def setup_run(tmp_path, *, multi=False, budget=8, approval=False):
    config = settings().model_copy(update={"researchos_data_dir": tmp_path / "data"})
    library = Library(config.researchos_data_dir)
    titles = ("Alpha", "Beta") if multi else ("Alpha",)
    ids = tuple(library.put_pdf(pdf(f"{t} feedback", "Protocol"), title=t).id for t in titles)
    request = Request(
        question="Compare feedback",
        mode="live",
        library_ids=ids,
        max_model_calls=budget,
        require_approval=approval,
    )
    return request, config, library.corpus(ids)


def contradiction(response):
    reply = response.json()
    message = reply["choices"][0]["message"]
    message["content"] = message["content"].replace("supported", "contradicted")
    return httpx.Response(200, json=reply)


def check_unconfirmed(run, roles):
    assert run.report.status == "partial"
    assert run.report.stop_reason == "verify_unconfirmed"
    assert run.report.dropped_claims > 0 and not run.report.references
    assert not run.report.summary_claims and not run.report.comparison
    assert "未确认" in run.report.limitations[0].text
    assert "无法回溯" not in (run.directory / "report.md").read_text(encoding="utf-8")
    usage = json.loads((run.directory / "usage.json").read_bytes())
    assert usage["model_calls"] == len(roles)
    assert usage["unknown_operations"] == usage["model_calls_without_usage"] == 1
    assert usage["input_tokens"] is usage["output_tokens"] is None
    results = json.loads((run.directory / "retrieval.json").read_bytes())
    assert not results["published_ids"] and results["searches"][0]["merged_ids"]
    draft = results["drafts"][-1]
    assert draft["verify_error"] == "unknown_operation" and not draft["writer_error"]
    assert draft["unverified_ids"] == draft["cited_ids"] and not draft["rejected_ids"]
    events = [
        json.loads(line) for line in (run.directory / "events.jsonl").read_bytes().splitlines()
    ]
    assert any(
        e["event_type"] == "semantic_review_unavailable"
        and e["public_summary"] == "unknown_operation"
        for e in events
    )
    assert any(
        e["event_type"] == "repair_skipped" and e["details"]["error_code"] == "unknown_operation"
        for e in events
    )


@pytest.mark.parametrize(("budget", "multi"), [(4, False), (8, True)])
def test_unknown_verify_never_rewrites_or_resends(tmp_path, budget, multi):
    request, config, corpus = setup_run(tmp_path, multi=multi, budget=budget)
    roles = []
    handler = model_contract(roles, assign_facts=multi)

    def respond(req):
        response = handler(req)
        if roles[-1] == "verify" and roles.count("verify") == 1:
            raise httpx.ReadTimeout("uncertain", request=req)
        return response

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client, corpus=corpus)
    assert roles == ["planner", "critic", "writer", "verify"]
    check_unconfirmed(run, roles)


@pytest.mark.parametrize("timeout_on_repair", [False, True])
def test_verified_contradiction_still_allows_one_repair(tmp_path, timeout_on_repair):
    request, config, corpus = setup_run(tmp_path)
    roles = []
    handler = model_contract(roles)

    def respond(req):
        response = handler(req)
        if roles[-1] == "verify":
            if roles.count("verify") == 1:
                return contradiction(response)
            if timeout_on_repair:
                raise httpx.ReadTimeout("uncertain", request=req)
        return response

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client, corpus=corpus)
    assert roles == ["planner", "critic", "writer", "verify", "writer", "verify"]
    if timeout_on_repair:
        check_unconfirmed(run, roles)
    else:
        assert run.report.status == "completed" and len(run.report.references) == 1


def test_pending_verify_on_restart_stays_unconfirmed(tmp_path):
    request, config, corpus = setup_run(tmp_path)
    roles = []
    handler = model_contract(roles)
    root = tmp_path / "runs"

    def interrupt(req):
        response = handler(req)
        if roles[-1] == "verify":
            raise RuntimeError("interrupted after reservation")
        return response

    with (
        httpx.Client(transport=httpx.MockTransport(interrupt)) as client,
        pytest.raises(RuntimeError, match="interrupted after reservation"),
    ):
        execute(request, root, settings=config, client=client, corpus=corpus)
    (directory,) = root.iterdir()
    assert read_manifest(directory)["model"] == config.llm_model
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run = resume_run(directory.name, root, config, client=client)
        replay = resume_run(directory.name, root, config, client=client)
    assert replay.report == run.report
    assert roles == ["planner", "critic", "writer", "verify"]
    check_unconfirmed(run, roles)


@pytest.mark.parametrize("uncertain", [False, True])
def test_legacy_queued_rewrite_only_resumes_for_a_real_verdict(tmp_path, monkeypatch, uncertain):
    request, config, corpus = setup_run(tmp_path)
    roles = []
    handler = model_contract(roles)
    root = tmp_path / "runs"
    writer = Workflow.writer

    def first_pass(req):
        response = handler(req)
        if roles[-1] == "verify":
            if uncertain:
                raise httpx.ReadTimeout("uncertain", request=req)
            return contradiction(response)
        return response

    def legacy_repair(self, repairs, code="unknown_operation"):
        # Pre-0.5.9 scheduled repair even after the verifier timed out.
        assert code == "unknown_operation"
        return {"can_repair": True}

    def interrupted(self, state):
        if state.get("invalid"):
            raise RuntimeError("stopped before rewrite")
        return writer(self, state)

    with monkeypatch.context() as patch:
        patch.setattr(Workflow, "stop_unconfirmed_verify", legacy_repair)
        patch.setattr(Workflow, "writer", interrupted)
        with (
            httpx.Client(transport=httpx.MockTransport(first_pass)) as client,
            pytest.raises(RuntimeError, match="stopped before rewrite"),
        ):
            execute(request, root, settings=config, client=client, corpus=corpus)
    (directory,) = root.iterdir()
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run = resume_run(directory.name, root, config, client=client)
    if uncertain:
        assert roles == ["planner", "critic", "writer", "verify"]
        check_unconfirmed(run, roles)
    else:
        assert roles == ["planner", "critic", "writer", "verify", "writer", "verify"]
        assert run.report.status == "completed"


def test_unknown_writer_is_distinct_from_unconfirmed_verification(tmp_path):
    request, config, corpus = setup_run(tmp_path)
    roles = []
    handler = model_contract(roles)

    def respond(req):
        response = handler(req)
        if roles[-1] == "writer":
            raise httpx.ReadTimeout("uncertain", request=req)
        return response

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = execute(request, tmp_path / "runs", settings=config, client=client, corpus=corpus)
    assert roles == ["planner", "critic", "writer"]
    assert run.report.stop_reason == "writer_failed"
    assert run.report.references
    draft = json.loads((run.directory / "retrieval.json").read_bytes())["drafts"][0]
    assert draft["writer_error"] == "unknown_operation" and draft["verify_error"] is None


def test_failed_manifest_preserves_model(tmp_path):
    request, config, corpus = setup_run(tmp_path)
    root = tmp_path / "runs"
    with (
        httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(401))) as client,
        pytest.raises(ValueError, match="http_401"),
    ):
        execute(request, root, settings=config, client=client, corpus=corpus)
    (directory,) = root.iterdir()
    manifest = read_manifest(directory)
    assert manifest["status"] == "failed" and manifest["model"] == config.llm_model


@pytest.mark.parametrize("stop", [False, True])
def test_paused_model_and_stop_vs_decline_supplement(tmp_path, stop):
    request, config, corpus = setup_run(tmp_path, approval=True)
    roles = []
    handler = model_contract(roles, supplement=True)
    root = tmp_path / "runs"
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        run = execute(request, root, settings=config, client=client, corpus=corpus)
        manifest = read_manifest(run.directory)
        assert manifest["status"] == "awaiting_approval" and manifest["model"] == config.llm_model
        assert roles == ["planner", "critic"]
        if stop:
            cancel_run(root, run.run_id)
        result = resume_run(
            run.run_id, root, config, decision=None if stop else "deny", client=client
        )
    assert roles[2:] == ([] if stop else ["writer", "verify"])
    assert result.report.stop_reason == ("cancelled" if stop else "approval_denied")
    usage = json.loads((run.directory / "usage.json").read_bytes())
    assert usage["model_calls"] == len(roles) and usage["local_tool_calls"] == 1
