"""Synthetic StateGraph waves, model reservations and SQLite restarts only."""

import json
from contextlib import closing
from threading import Barrier, Event

import httpx
import pytest
from test_phase2_live import RIGHT_FEED, output, planned_task, settings
from test_phase4_evaluation import dataset as dataset
from test_planner_unconfirmed import role

from researchos import service
from researchos.contracts import Request
from researchos.graph.researcher import Researcher
from researchos.graph.workflow import Workflow
from researchos.persistence.run import RunStore
from researchos.providers.papers import LiveAdapter


def plan(*ids):
    return output({"version": 1, "tasks": [planned_task(key, "search_arxiv") for key in ids]})


def task(request):
    assert role(request) == "researcher"
    return json.loads(json.loads(request.content)["messages"][1]["content"])["task"]["id"]


def stopped(run, calls, *, evidence=False, missing_usage=1):
    assert run.report.stop_reason == "researcher_unconfirmed"
    assert run.report.status == ("partial" if evidence else "insufficient_evidence")
    assert bool(run.report.references) == evidence
    assert "可能已计费" in run.report.limitations[0].text
    usage = json.loads((run.directory / "usage.json").read_bytes())
    assert usage["model_calls"] == calls
    assert usage["unknown_operations"] == 1 and usage["model_calls_without_usage"] == missing_usage
    assert usage["input_tokens"] is usage["output_tokens"] is None
    events = [
        json.loads(line) for line in (run.directory / "events.jsonl").read_bytes().splitlines()
    ]
    assert [e["node"] for e in events if e["event_type"] == "researcher_unconfirmed"] == [
        "researcher"
    ]
    assert not any(
        e["event_type"] in ("report_drafted", "citations_checked", "approval_resolved")
        for e in events
    )
    return json.loads((run.directory / "task_results.json").read_bytes())


@pytest.mark.parametrize("repair", [False, True])
@pytest.mark.parametrize("native", [False, True])
def test_selection_timeout_stops_future_waves_and_critique(tmp_path, repair, native):
    sent = []

    def respond(request):
        sent.append(role(request))
        if sent[-1] == "planner":
            return plan("a", "b")
        assert task(request) == "a"
        if repair and len(sent) == 2:
            return output({})
        raise httpx.ReadTimeout("uncertain", request=request)

    config = settings()
    if not native:
        config = config.model_copy(update={"llm_base_url": "https://example.invalid/v1"})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = service.run_online(
            Request(question="Example", mode="live", max_concurrency=1), config, tmp_path, client
        )
    assert sent == ["planner"] + ["researcher"] * (1 + repair)
    tasks = stopped(run, len(sent))
    assert tasks["a"]["reason"] == "researcher_unconfirmed"
    assert tasks["a"]["status"] == "failed"
    assert tasks["b"]["status"] == "skipped" and tasks["b"]["reason"] == "blocked_by_unconfirmed"


@pytest.mark.parametrize("retry", [None, "repair", "http"])
def test_reserved_peer_can_finish_but_no_repair_or_late_reservation(tmp_path, monkeypatch, retry):
    # a and b are already at the transport. c has a worker but no reservation.
    # d belongs to a later wave. Force the outcome without relying on sleep.
    active = Barrier(2, timeout=10)
    failed = Event()
    finish = RunStore.finish
    choose = LiveAdapter.choose
    sent = []

    def record(store, key, *args, **kwargs):
        finish(store, key, *args, **kwargs)
        if kwargs.get("status") == "unknown":
            failed.set()

    def delayed(adapter, item, deps):
        if item.id == "c":
            assert failed.wait(10)
        return choose(adapter, item, deps)

    monkeypatch.setattr(RunStore, "finish", record)
    monkeypatch.setattr(LiveAdapter, "choose", delayed)

    def respond(request):
        if request.method == "GET":
            assert not retry and request.url.host == "export.arxiv.org"
            return httpx.Response(200, content=RIGHT_FEED)
        if role(request) == "planner":
            return plan("a", "b", "c", "d")
        key = task(request)
        assert key in ("a", "b") and key not in sent
        sent.append(key)
        active.wait()
        if key == "a":
            raise httpx.ReadTimeout("uncertain", request=request)
        assert failed.wait(10)
        if retry == "http":
            return httpx.Response(503)
        return output({}) if retry else output(call="search_arxiv")

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        run = service.run_online(
            Request(question="Test", mode="live"), settings(), tmp_path, client
        )
    assert sorted(sent) == ["a", "b"]
    tasks = stopped(run, 3, evidence=not retry, missing_usage=1 + (retry == "http"))
    for key in ("c", "d"):
        assert (
            tasks[key]["status"] == "skipped" and tasks[key]["reason"] == "blocked_by_unconfirmed"
        )
    if retry:
        assert tasks["b"]["status"] == "failed"
        assert tasks["b"]["reason"] == "researcher_retry_blocked"
    else:
        assert tasks["b"]["status"] == "completed"
        assert tasks["b"]["evidence_ids"] == [run.report.references[0].evidence.evidence_id]
        assert "原文摘录" in run.report.sections[0].claims[0].text
    usage = json.loads((run.directory / "usage.json").read_bytes())
    assert usage["external_tool_calls"] == int(not retry)


def test_restart_preserves_finished_peer_and_rejects_changed_pending_selection(
    tmp_path, dataset, monkeypatch
):
    root = tmp_path / "runs"
    complete = Event()
    finish = RunStore.finish
    sent = []
    # Delimiters in model-provided IDs must not confuse exact operation scopes.
    key = "a:researcher:a:*"

    def record(store, op, *args, **kwargs):
        finish(store, op, *args, **kwargs)
        if op.startswith("local:"):
            complete.set()

    monkeypatch.setattr(RunStore, "finish", record)

    def respond(request):
        if role(request) == "planner":
            return plan(key, "a", "d")
        name = task(request)
        sent.append(name)
        if name == key:
            assert complete.wait(10)
            raise RuntimeError("interrupted")
        assert name == "a"
        reply = output(call="search_arxiv").json()
        reply["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = json.dumps(
            {"query": "attention"}
        )
        return httpx.Response(200, json=reply)

    request = Request(question="Test", mode="live", max_concurrency=2)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(RuntimeError, match="interrupted"):
            service.execute(
                request,
                root,
                settings=settings(),
                client=client,
                corpus=dataset.corpus_for(dataset.tasks[0]),
            )
        (path,) = root.iterdir()
        with closing(RunStore(path / "run.sqlite3")) as store:
            assert list(store.model_attempts("task:a", "researcher", "a").values()) == ["done"]
            assert store.unconfirmed_selection(include_pending=True)
            assert not store.unconfirmed_selection()
        choose = LiveAdapter.choose

        def checked(adapter, item, deps):
            assert item.id != key, "pending selection rebuilt"
            return choose(adapter, item, deps)

        monkeypatch.setattr(LiveAdapter, "choose", checked)
        run = service.resume_run(path.name, root, settings(), client=client)
        assert service.resume_run(path.name, root, settings(), client=client).report == run.report
    assert sorted(sent) == ["a", key]
    tasks = stopped(run, 3, evidence=True)
    assert tasks[key]["reason"] == "researcher_unconfirmed"
    assert tasks["a"]["status"] == "completed"
    assert tasks["d"]["status"] == "skipped"
    trace = json.loads((path / "retrieval.json").read_bytes())
    assert len(trace["searches"]) == 1 and not trace["published_ids"] and not trace["drafts"]


@pytest.mark.parametrize("pending", [False, True])
def test_old_approval_with_unconfirmed_selection_cannot_start_supplement(
    tmp_path, monkeypatch, pending
):
    def respond(request):
        if role(request) == "planner":
            return plan("a")
        if role(request) == "researcher":
            raise httpx.ReadTimeout("uncertain", request=request)
        assert role(request) == "critic"
        return output(
            {
                "task_id": "check",
                "verdict": "insufficient",
                "stop_recommendation": False,
                "summary": "missing",
                "gap": {
                    "gap_id": "missing",
                    "description": "extra",
                    "evidence_type": "full_text",
                    "suggested_query": {"terms": ["extra"]},
                    "acceptance": "found",
                },
            }
        )

    with (
        monkeypatch.context() as patch,
        httpx.Client(transport=httpx.MockTransport(respond)) as client,
    ):
        # Simulate an old graph that advanced to approval after an unresolved request.
        select = Researcher.select

        def legacy(worker, state):
            assert select(worker, state) == {"error": "researcher_unconfirmed"}
            return {"error": "unknown_operation"}

        patch.setattr(Researcher, "select", legacy)
        patch.setattr(RunStore, "unconfirmed_selection", lambda *_: False)
        patch.setattr(Workflow, "unconfirmed_stage", lambda *_: None)
        run = service.run_online(
            Request(question="Test", mode="live", require_approval=True),
            settings(),
            tmp_path,
            client,
        )
        assert run.report is None
    if pending:
        with closing(RunStore(run.directory / "run.sqlite3")) as store, store.db:
            store.db.execute("UPDATE operations SET status='pending' WHERE status='unknown'")
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: pytest.fail("new request"))
    ) as client:
        resumed = service.resume_run(
            run.run_id, tmp_path, settings(), decision="approve", client=client
        )
    stopped(resumed, 3)
    assert "已停止后续模型调用" in resumed.report.limitations[0].text


def test_unconfirmed_external_search_does_not_implicate_a_model_selection(tmp_path):
    roles = []

    def respond(request):
        if request.method == "GET":
            raise RuntimeError("external interruption")
        roles.append(role(request))
        if roles[-1] == "planner":
            return plan("a")
        if roles[-1] == "researcher":
            return output(call="search_arxiv")
        if roles[-1] == "critic":
            return output(
                dict(
                    task_id="check",
                    verdict="insufficient",
                    stop_recommendation=True,
                    summary="empty",
                )
            )
        assert roles[-1] == "writer"
        return output({})

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        with pytest.raises(RuntimeError, match="external interruption"):
            service.run_online(Request(question="Test", mode="live"), settings(), tmp_path, client)
        (path,) = tmp_path.iterdir()
        run = service.resume_run(path.name, tmp_path, settings(), client=client)
    assert roles == ["planner", "researcher", "critic", "writer"]
    assert run.report.stop_reason == "insufficient_evidence"
    assert (
        json.loads((path / "task_results.json").read_bytes())["a"]["reason"] == "unknown_operation"
    )
