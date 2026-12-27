import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from researchos.api.app import create_app, serve
from researchos.config import Settings
from researchos.persistence.memory import Memory, Scope

# AnyIO's event loop uses a local Unix socket pair. No network HTTP transport is used.
pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
QUESTION = "比较方法甲和方法乙，请检查实验条件。"


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, researchos_data_dir=tmp_path / "data")
    with TestClient(
        create_app(settings, tmp_path / "runs", allowed_hosts=frozenset({"testserver"}))
    ) as consumer:
        yield consumer


def start(client, **overrides):
    reply = client.post("/api/runs", json={"question": QUESTION, **overrides})
    assert reply.status_code == 202, reply.text
    return f"/api/runs/{reply.json()['run_id']}"


def wait_state(client, url, statuses):
    until = time.monotonic() + 7
    while time.monotonic() < until:
        reply = client.get(url)
        assert reply.status_code == 200, reply.text
        run = reply.json()
        if run["status"] in statuses:
            return run
        time.sleep(0.025)
    pytest.fail(f"unexpected final status: {run['status']}, {run.get('error')}")


def event_ids(body):
    return [int(line[4:]) for line in body.splitlines() if line.startswith("id: ")]


def test_pdf_module_worker_uses_javascript_even_with_plain_text_system_mapping(tmp_path):
    import mimetypes

    assets = tmp_path / "assets"
    assets.mkdir()
    (tmp_path / "index.html").write_text("test", encoding="utf-8")
    (assets / "pdf.worker.mjs").write_text("export {}", encoding="utf-8")
    previous = mimetypes.guess_type("pdf.worker.mjs")[0]
    try:
        mimetypes.add_type("text/plain", ".mjs")
        app = create_app(Settings(_env_file=None), tmp_path / "runs", tmp_path)
        with TestClient(app, base_url="http://127.0.0.1") as browser:
            response = browser.get("/assets/pdf.worker.mjs")
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/javascript")
            assert response.headers["x-content-type-options"] == "nosniff"
    finally:
        mimetypes.add_type(previous or "text/javascript", ".mjs")


def test_start_status_report_evidence_download_and_sse_replay(client):
    url = start(client)
    done = wait_state(client, url, {"completed"})
    assert [plan["version"] for plan in done["plans"]] == [1, 2]
    assert done["remaining"]["tools"] == 15
    assert done["usage"]["model_calls"] == 0
    stream = client.get(f"{url}/events")
    assert stream.headers["content-type"].startswith("text/event-stream")
    assert "event: settled" in stream.text
    full = event_ids(stream.text)
    assert full == list(range(1, len(full) + 1))
    again = client.get(f"{url}/events?after=1", headers={"Last-Event-ID": str(full[-3])})
    assert event_ids(again.text) == full[-2:]
    report = client.get(f"{url}/report").json()
    evidence_id = report["references"][0]["evidence"]["evidence_id"]
    card = client.get(f"{url}/evidence/{evidence_id}").json()
    assert card["verified"] and card["evidence"]["exact_span"]
    assert client.get(f"{url}/evidence/unknown").status_code == 404
    downloaded = client.get(f"{url}/report?format=md&download=true")
    assert (
        downloaded.status_code == 200 and "attachment" in downloaded.headers["content-disposition"]
    )
    assert "离线研究报告" in downloaded.text
    assert client.get("/api/runs").json()[0]["run_id"] == done["run_id"]


def test_delete_one_history_record_and_respect_process_lock(client, tmp_path):
    from researchos.persistence.run import exclusive_run

    target = start(client)
    existing = start(client)
    done = wait_state(client, target, {"completed"})
    wait_state(client, existing, {"completed"})
    folder = tmp_path / "runs" / done["run_id"]
    with exclusive_run(folder):
        assert client.delete(target).status_code == 409
    assert client.get(target + "/report").status_code == 200
    assert client.delete(target).status_code == 204
    assert not folder.exists()
    assert client.delete(target).status_code == 404
    assert client.get(target + "/report").status_code == 404
    assert len(client.get("/api/runs").json()) == 1
    assert client.get(existing + "/report").status_code == 200


def test_approval_cancel_resume_and_security(client):
    url = start(client, require_approval=True)
    paused = wait_state(client, url, {"awaiting_approval"})
    assert paused["approval"]["description"]
    assert client.post(f"{url}/resume", json={}).status_code == 409
    assert client.get(f"{url}/report").status_code == 409
    assert client.post(f"{url}/cancel").status_code == 202
    assert client.post(f"{url}/resume", json={}).status_code == 202
    final = wait_state(client, url, {"partial"})
    assert final["stop_reason"] == "cancelled" and len(final["plans"]) == 1
    assert client.post("/api/runs", json={"question": QUESTION, "mode": "live"}).status_code == 400
    assert (
        client.post("/api/runs", json={"question": QUESTION, "user_id": "other"}).status_code == 422
    )
    assert client.get("/api/runs", headers={"Host": "remote.invalid"}).status_code == 400
    cross_site = client.post(
        "/api/runs", headers={"Origin": "http://remote.invalid"}, json={"question": QUESTION}
    )
    assert cross_site.status_code == 403
    with pytest.raises(ValueError, match="仅允许"):
        serve("0.0.0.0", 8000, Settings(_env_file=None), Path("runs"), Path("web/dist"))


def test_reports_resume_after_approval_exposes_only_local_memory(client, tmp_path):
    store = Memory(tmp_path / "data" / "memory.sqlite3")
    store.set_preference(Scope("local", "default"), "max_tools", 8)
    store.set_preference(Scope("remote", "default"), "max_tools", 1)
    assert client.get("/api/memory").json()["preferences"] == {"max_tools": 8}
    assert client.delete("/api/memory/max_tools").json() == {"deleted": True}
    assert store.preferences(Scope("remote", "default")) == {"max_tools": 1}
    url = start(client, require_approval=True)
    wait_state(client, url, {"awaiting_approval"})
    assert client.post(f"{url}/resume", json={"decision": "approve"}).status_code == 202
    done = wait_state(client, url, {"completed"})
    assert done["plans"][1]["gap_id"]
    assert client.post(f"{url}/resume", json={"decision": "approve"}).status_code == 409


def test_live_native_responses_allow_display_title_and_select_only_one_tool(tmp_path):
    import httpx

    from researchos.providers.chat import ChatClient
    from researchos.providers.papers import LivePlan
    from researchos.storage import Trace

    plan = LivePlan.model_validate(
        {
            "version": 1,
            "tasks": [
                {
                    "id": "react-orig",
                    "title": "ReAct 原论文",
                    "objective": "找原论文",
                    "acceptance": "原始摘要",
                    "query": {"terms": ["ReAct"]},
                }
            ],
        }
    )
    assert plan.tasks[0].objective == "找原论文"

    def send(request):
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "tool_calls": [
                                {
                                    "function": {
                                        "name": "search_arxiv",
                                        "arguments": '{"query":"ReAct"}',
                                    }
                                },
                                {
                                    "function": {
                                        "name": "search_openalex",
                                        "arguments": '{"query":"ReAct Yao"}',
                                    }
                                },
                            ]
                        },
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(send)) as transport:
        chat = ChatClient(
            transport,
            "https://api.deepseek.com",
            "deepseek-flash",
            "local-mock",
            6,
            Trace("mock", tmp_path / "events.jsonl"),
            float("inf"),
        )
        action = chat.action({}, ("search_arxiv", "search_openalex"), "react-orig")
    assert action.tool == "search_arxiv" and chat.calls == 1
    assert "extra_tool_suggestions" in (tmp_path / "events.jsonl").read_text()


def test_concurrent_resume_does_not_duplicate_the_job(client, monkeypatch):
    from threading import Event

    from researchos.api import jobs

    original = jobs.resume_run
    entered, release = Event(), Event()

    def gated(*args, **kwargs):
        entered.set()
        assert release.wait(4)
        return original(*args, **kwargs)

    url = start(client, require_approval=True)
    wait_state(client, url, {"awaiting_approval"})
    monkeypatch.setattr(jobs, "resume_run", gated)
    try:
        assert client.post(f"{url}/resume", json={"decision": "approve"}).status_code == 202
        assert entered.wait(4)
        assert client.post(f"{url}/resume", json={"decision": "approve"}).status_code == 409
    finally:
        release.set()
    assert wait_state(client, url, {"completed"})["usage"]["local_tool_calls"] == 3
