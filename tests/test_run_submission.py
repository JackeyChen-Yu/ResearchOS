"""Local admission receipts never resend a model request or store a user's draft."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_phase5_api import QUESTION, wait_state

from researchos.api.app import create_app
from researchos.api.jobs import Jobs
from researchos.api.submissions import HEADER
from researchos.config import Settings
from researchos.persistence.sqlite_paths import windows_path

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, researchos_data_dir=tmp_path / "data")
    app = create_app(settings, tmp_path / "runs")
    with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as browser:
        yield browser


def test_lost_reply_is_recoverable_even_after_completion(client, tmp_path):
    key = uuid4().hex
    headers = {HEADER: key}
    body = {"question": QUESTION}
    assert client.get("/api/submission", headers=headers).json() == {"status": "unknown"}
    assert client.post("/api/runs", headers=headers, json=body).status_code == 202
    reply = client.get("/api/submission", headers=headers)
    assert reply.headers["cache-control"] == "no-store"
    run_id = reply.json()["run_id"]
    assert reply.json() == {"status": "accepted", "run_id": run_id}
    url = f"/api/runs/{run_id}"
    wait_state(client, url, {"completed"})
    for item in ("manifest.json", "request.json"):
        assert key not in (tmp_path / "runs" / run_id / item).read_text(encoding="utf8")
    for question in (QUESTION, "另一项任务"):
        duplicate = client.post("/api/runs", headers=headers, json={"question": question})
        assert duplicate.status_code == 409
        assert duplicate.headers["x-researchos-submission-used"] == "1"
    assert len(client.get("/api/runs").json()) == 1
    assert client.get("/api/submission", headers=headers).json() == reply.json()
    assert client.delete(url).status_code == 204
    assert client.get("/api/submission", headers=headers).json() == {"status": "unavailable"}
    assert client.post("/api/runs", headers=headers, json=body).status_code == 409
    assert client.get("/api/runs").json() == []


def test_parallel_request_sees_pending_and_cannot_enqueue_again(client, monkeypatch):
    entered, finish = Event(), Event()
    original = Jobs.start
    headers = {HEADER: uuid4().hex}
    calls = []

    def delayed(*args, **kwargs):
        calls.append(True)
        entered.set()
        assert finish.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(Jobs, "start", delayed)
    body = {"question": QUESTION}
    with ThreadPoolExecutor(max_workers=1) as pool:
        task = pool.submit(client.post, "/api/runs", headers=headers, json=body)
        try:
            assert entered.wait(5)
            assert client.get("/api/submission", headers=headers).json() == {"status": "pending"}
            assert client.post("/api/runs", headers=headers, json=body).status_code == 409
        finally:
            finish.set()
        assert task.result(timeout=10).status_code == 202
    assert calls == [True]


def test_ambiguous_failure_cannot_reuse_key(client, monkeypatch):
    def uncertain(*args, **kwargs):
        raise RuntimeError("unknown submission outcome")

    headers = {HEADER: uuid4().hex}
    monkeypatch.setattr(Jobs, "start", uncertain)
    body = {"question": QUESTION}
    assert client.post("/api/runs", headers=headers, json=body).status_code == 500
    assert client.get("/api/submission", headers=headers).json() == {"status": "unknown"}
    assert client.post("/api/runs", headers=headers, json=body).status_code == 409


def test_receipt_validation_and_explicit_rejection(client):
    assert client.get("/api/submission").status_code == 400
    bad = {HEADER: "not-a-receipt"}
    assert client.get("/api/submission", headers=bad).status_code == 422
    assert client.post("/api/runs", headers=bad, json={"question": QUESTION}).status_code == 422
    headers = {HEADER: uuid4().hex}
    body = {"question": QUESTION, "mode": "live"}
    assert client.post("/api/runs", headers=headers, json=body).status_code == 400
    assert client.get("/api/submission", headers=headers).json() == {"status": "unknown"}
    assert client.get("/api/runs").json() == []


def test_partial_removal_is_listed_and_can_be_retried_without_touching_live_runs(
    client, monkeypatch, tmp_path
):
    from researchos.api import jobs

    reply = client.post("/api/runs", json={"question": QUESTION})
    run_id = reply.json()["run_id"]
    url = f"/api/runs/{run_id}"
    wait_state(client, url, {"completed"})
    directory = tmp_path / "runs"
    pending = "/api/pending-deletions"
    retry = f"{pending}/{run_id}"
    assert client.delete(retry).status_code == 404
    assert client.get(url).status_code == 200

    def blocked(path):
        assert path.parent == windows_path(directory)
        raise PermissionError("private path")

    with monkeypatch.context() as patch:
        patch.setattr(jobs, "rmtree", blocked)
        assert client.delete(url).status_code == 500
        assert client.get(url).status_code == 404
        listing = client.get(pending)
        assert listing.headers["cache-control"] == "no-store" and listing.json() == [run_id]
        again = client.delete(retry)
        assert again.status_code == 500 and "private" not in again.text
    assert client.delete(retry).status_code == 204
    assert client.get(pending).json() == []
    assert not (directory / f".removing-{run_id}").exists()
    assert client.delete(retry).status_code == 404
