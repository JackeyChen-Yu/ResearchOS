"""Recover B1 from the real SQLite checkpoint without resending its decision."""

import json

import httpx
import pytest
from test_phase2_live import output, settings

from researchos.contracts import Request
from researchos.graph.workflow import Workflow
from researchos.providers.chat import ChatClient
from researchos.service import execute, resume_run
from researchos.tools.local import Fixture, LocalCorpus


def setup_trial(budget=4):
    request = Request(
        question="Which mechanism?",
        mode="live",
        strategy="B1",
        max_model_calls=budget,
        max_tools=2,
        max_rounds=2,
    )
    corpus = LocalCorpus(
        [
            Fixture(
                id="p1",
                title="Test paper",
                text="An attention mechanism.",
                tags=(),
                source_type="paper",
                canonical_url="https://example.org/test",
            )
        ]
    )
    return request, corpus


def transport(roles, *, interrupt_at=None):
    def respond(request):
        system, user = json.loads(request.content)["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        data = json.loads(user["content"])
        roles.append((role, data.get("search_allowed")))
        if len(roles) == interrupt_at:
            raise RuntimeError("interrupted")
        if role == "agent":
            if not data["previous_queries"]:
                return output({"query": {"terms": ["attention"], "match": "any", "limit": 5}})
            item = data["evidence"][0]
            return output(
                {
                    "evidence_sufficient": True,
                    "draft": {
                        "summary_claims": [
                            {
                                "claim_id": "fact",
                                "kind": "fact",
                                "text": item["text"],
                                "evidence_ids": [item["evidence_id"]],
                            }
                        ]
                    },
                }
            )
        assert role == "verify"
        return output({"items": [{"claim_id": "fact", "verdict": "supported", "reason": "test"}]})

    return httpx.MockTransport(respond)


@pytest.mark.parametrize("interrupted", [1, 2])
def test_unknown_agent_never_replayed_even_as_permission_changes(tmp_path, interrupted):
    req, corpus = setup_trial()
    root = tmp_path / "runs"
    roles = []
    with httpx.Client(transport=transport(roles, interrupt_at=interrupted)) as client:
        with pytest.raises(RuntimeError, match="interrupted"):
            execute(req, root, settings=settings(), client=client, corpus=corpus)
        (run,) = root.iterdir()
        result = resume_run(run.name, root, settings(), client=client)
        assert resume_run(run.name, root, settings(), client=client).report == result.report
    assert roles == [("agent", True)] * interrupted
    usage = json.loads((run / "usage.json").read_bytes())
    assert usage["model_calls"] == interrupted and usage["unknown_operations"] == 1
    assert usage["local_tool_calls"] == interrupted - 1
    assert usage["input_tokens"] is usage["output_tokens"] is None
    assert result.report.stop_reason == "writer_failed"
    assert not result.report.references
    assert "未确认" in (run / "report.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("drift", [False, True])
def test_recover_recorded_decision_matches_original_prompt_only(tmp_path, monkeypatch, drift):
    req, corpus = setup_trial()
    root = tmp_path / "runs"
    roles = []
    original = Workflow.agent

    def interrupt(flow, state):
        result = original(flow, state)
        if len(roles) == 2:
            raise RuntimeError("after answer")
        return result

    monkeypatch.setattr(Workflow, "agent", interrupt)
    with httpx.Client(transport=transport(roles)) as client:
        with pytest.raises(RuntimeError, match="after answer"):
            execute(req, root, settings=settings(), client=client, corpus=corpus)
        monkeypatch.setattr(Workflow, "agent", original)
        if drift:
            make = ChatClient.data
            monkeypatch.setattr(
                ChatClient, "data", lambda self, r, i, c: make(self, r, i + " changed", c)
            )
        (run,) = root.iterdir()
        result = resume_run(run.name, root, settings(), client=client)
    assert roles == [("agent", True)] * 2 + ([] if drift else [("verify", None)])
    assert result.report.stop_reason == ("writer_failed" if drift else "evidence_sufficient")
    assert bool(result.report.references) is not drift
    usage = json.loads((run / "usage.json").read_bytes())
    assert usage["model_calls"] == len(roles)
    assert usage["unknown_operations"] == 0


@pytest.mark.parametrize(
    ("stage", "legacy", "drift", "pending"),
    [
        ("writer", False, True, False),
        ("writer", False, True, True),
        ("verify", False, True, False),
        ("verify", False, True, True),
        ("writer", True, False, False),
        ("writer", True, True, False),
        ("writer", True, True, True),
        ("writer", True, False, True),
    ],
)
def test_paper_recovery_matches_one_step_only(tmp_path, monkeypatch, stage, legacy, drift, pending):
    import sqlite3
    from contextlib import closing

    from test_pdf_research import model_contract
    from test_verify_unconfirmed import contradiction, setup_run

    req, config, corpus = setup_run(tmp_path)
    roles = []
    root = tmp_path / "runs"
    respond = model_contract(roles)
    target = 2 if legacy else 1

    def handler(request):
        response = respond(request)
        if pending and roles[-1] == stage and roles.count(stage) == target:
            raise RuntimeError("interrupted")
        if roles[-1] == "verify" and roles.count("verify") == 1 and legacy:
            return contradiction(response)
        return response

    original = getattr(Workflow, stage)

    def interrupt(flow, state):
        result = original(flow, state)
        if roles.count(stage) == target:
            raise RuntimeError("interrupted")
        return result

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(Workflow, stage, interrupt)
        with pytest.raises(RuntimeError, match="interrupted"):
            execute(req, root, settings=config, client=client, corpus=corpus)
        monkeypatch.setattr(Workflow, stage, original)
        (run,) = root.iterdir()
        if legacy:
            with closing(sqlite3.connect(run / "run.sqlite3")) as db, db:
                # Through 0.5.13 the revision number was incremented after model dispatch.
                changed = db.execute(
                    "UPDATE operations SET key=replace(key,'writer:1:1:', 'writer:1:0:') "
                    "WHERE key LIKE 'model:v1:writer:1:1:%'"
                )
                assert changed.rowcount == 1
        if drift:
            make = ChatClient.data
            monkeypatch.setattr(
                ChatClient, "data", lambda self, r, i, c: make(self, r, i + " updated", c)
            )
        prior = roles.copy()
        result = resume_run(run.name, root, config, client=client)
    if drift or pending:
        assert roles == prior
        assert result.report.stop_reason == (
            "verify_unconfirmed" if stage == "verify" else "writer_failed"
        )
        assert not result.report.comparison
        if stage == "verify":
            assert not result.report.references
    else:
        assert roles == prior + ["verify"]
        assert result.report.status == "completed"
    counts = json.loads((run / "usage.json").read_bytes())
    assert counts["model_calls"] == len(roles)
    assert counts["unknown_operations"] == int(pending)


def test_recorded_retry_restores_original_permission_without_refunding_usage(tmp_path, monkeypatch):
    req, corpus = setup_trial(budget=5)
    roles = []
    root = tmp_path / "runs"
    original = Workflow.agent
    delegate = transport(roles)

    def retry(request):
        if len(roles) == 1:
            roles.append(("retry", None))
            return httpx.Response(429, headers={"Retry-After": "0.1"})
        return delegate.handle_request(request)

    def stop(flow, state):
        result = original(flow, state)
        if len(roles) == 3:
            raise RuntimeError("interrupted")
        return result

    with httpx.Client(transport=httpx.MockTransport(retry)) as client:
        monkeypatch.setattr(Workflow, "agent", stop)
        with pytest.raises(RuntimeError, match="interrupted"):
            execute(req, root, settings=settings(), client=client, corpus=corpus)
        (run,) = root.iterdir()
        monkeypatch.setattr(Workflow, "agent", original)
        result = resume_run(run.name, root, settings(), client=client)
    assert roles == [("agent", True), ("retry", None), ("agent", True), ("verify", None)]
    assert result.report.status == "completed"
    counts = json.loads((run / "usage.json").read_bytes())
    assert counts["model_calls"] == 4
    assert counts["model_calls_without_usage"] == 1
    assert counts["unknown_operations"] == 0


@pytest.mark.parametrize("stage", ["planner", "critic"])
@pytest.mark.parametrize("change", ["none", "primary", "correction"])
def test_replay_distinguishes_schema_correction_from_changed_inputs(
    tmp_path, monkeypatch, stage, change
):
    from test_pdf_research import model_contract
    from test_verify_unconfirmed import setup_run

    req, config, corpus = setup_run(tmp_path)
    roles = []
    root = tmp_path / "runs"
    respond = model_contract(roles)

    def repaired(request):
        current = (
            json.loads(request.content)["messages"][0]["content"].split("的 ")[1].split("。")[0]
        )
        if current == stage and stage not in roles:
            roles.append(stage)
            return output({})
        return respond(request)

    original = getattr(Workflow, stage)

    def stop(flow, state):
        original(flow, state)
        raise RuntimeError("before checkpoint")

    with httpx.Client(transport=httpx.MockTransport(repaired)) as client:
        monkeypatch.setattr(Workflow, stage, stop)
        with pytest.raises(RuntimeError, match="before checkpoint"):
            execute(req, root, settings=config, client=client, corpus=corpus)
        monkeypatch.setattr(Workflow, stage, original)
        (run,) = root.iterdir()
        prior = roles.copy()
        assert roles.count(stage) == 2
        if change == "none":
            finished = resume_run(run.name, root, config, client=client)
            assert finished.report.status == "completed" and roles.count(stage) == 2
        else:
            make = ChatClient.data

            def modified(self, r, i, c):
                if r == stage and (change == "primary" or "validation_feedback" in c):
                    i += " revised"
                return make(self, r, i, c)

            monkeypatch.setattr(ChatClient, "data", modified)
            with pytest.raises(ValueError, match="replay_mismatch"):
                resume_run(run.name, root, config, client=client)
            assert roles == prior
            assert (
                json.loads((run / "manifest.json").read_bytes())["stop_reason"] == "replay_mismatch"
            )
        usage = json.loads((run / "usage.json").read_bytes())
        assert usage["model_calls"] == len(roles) and usage["unknown_operations"] == 0
