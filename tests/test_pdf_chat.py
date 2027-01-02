"""Reader chat against a temporary library and an in-memory model transport."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest
from test_library import HEADERS, KEY, ROOT, app_client, intercept
from test_pdf_research import pdf

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
QUESTION = {"question": "What about the last experiment?", "allow_external": True}


def imported(client, *pages):
    item = client.post(ROOT + "/import?title=sample", headers=HEADERS, content=pdf(*pages)).json()
    path = f"{ROOT}/{item['id']}"
    assert client.patch(path, json={"notes": "private-draft"}).is_success
    return path + "/chat", {
        "X-ResearchOS-PDF": item["pdf_sha256"],
        "X-ResearchOS-Connection": client.get("/api/preferences").json()["revision"],
    }


def setup_model(monkeypatch, sent):
    def respond(request):
        assert KEY.encode() not in request.content and b"private-draft" not in request.content
        sent.append(json.loads(json.loads(request.content)["messages"][1]["content"]))
        message = {"content": "Details [第3页] [p.2] [p.999] " + KEY}
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": message}]}
        )

    intercept(monkeypatch, respond)


def test_chat_uses_every_readable_page_and_keeps_physical_numbers(tmp_path, monkeypatch):
    sent = []
    setup_model(monkeypatch, sent)
    with app_client(tmp_path) as client:
        path, headers = imported(client, "alpha text", "", "last experiment")
        history = [{"question": "Which methods?", "answer": "Earlier reply [p.1]"}]
        reply = client.post(path, json=QUESTION | {"history": history}, headers=headers)
        assert reply.is_success and KEY not in reply.text
        result = reply.json()
        assert result["pages"] == [3] and "[p.3]" in result["answer"]
        assert "[p.2]" not in result["answer"] and "[p.999]" not in result["answer"]
        assert result["readable_pages"] == 2 and result["total_pages"] == 3
        assert not result["sampled"] and len(sent) == 1
        assert sent[0]["pages"] == {"1": "alpha text", "3": "last experiment"}
        assert sent[0]["history"] == history


def test_chat_requires_confirmation_current_pdf_and_model(tmp_path, monkeypatch):
    sent = []
    setup_model(monkeypatch, sent)
    with app_client(tmp_path) as client:
        path, headers = imported(client, "alpha text")
        assert client.post(path, json=QUESTION).status_code == 422
        assert client.post(path, json={"question": "why"}, headers=headers).status_code == 400
        for name, value in headers.items():
            stale = headers | {name: "0" * len(value)}
            assert client.post(path, json=QUESTION, headers=stale).status_code == 409
        assert not sent


def test_chat_long_document_searches_past_the_prefix(tmp_path, monkeypatch):
    sent = []
    pages = ["common words " * 400 + f"end {i}" for i in range(20)]
    pages[-1] += " calibrationcheck"
    setup_model(monkeypatch, sent)
    with app_client(tmp_path) as client:
        path, headers = imported(client, *pages)
        query = QUESTION | {"question": "Compare page 17 with calibrationcheck"}
        reply = client.post(path, json=query, headers=headers)
        assert reply.json()["sampled"] and sent[0]["excerpts_only"]
        excerpts = sent[0]["pages"]
        assert len(excerpts) == 20 and sum(map(len, excerpts.values())) <= 60_000
        assert "calibrationcheck" in excerpts["20"] and "end 16" in excerpts["17"]


def test_chat_timeout_not_retried_and_blank_document_stays_local(tmp_path, monkeypatch):
    calls = []

    def timeout(request):
        calls.append(request.url)
        raise httpx.ReadTimeout(KEY, request=request)

    intercept(monkeypatch, timeout)
    with app_client(tmp_path) as client:
        path, headers = imported(client, "")
        assert client.post(path, json=QUESTION, headers=headers).status_code == 422
        assert not calls
        path, headers = imported(client, "legible text")
        reply = client.post(path, json=QUESTION, headers=headers)
        assert reply.status_code == 502 and len(calls) == 1
        assert KEY not in reply.text and "可能已计费" in reply.text


def test_chat_blocks_duplicate_charges_while_pending(tmp_path, monkeypatch):
    started, release = Event(), Event()
    calls = []

    def respond(request):
        calls.append(request.url)
        started.set()
        assert release.wait(8)
        choice = {"finish_reason": "stop", "message": {"content": "Accepted [p.1]"}}
        return httpx.Response(200, json={"choices": [choice]})

    intercept(monkeypatch, respond)
    with app_client(tmp_path) as client, ThreadPoolExecutor(max_workers=1) as pool:
        path, headers = imported(client, "first experiment")
        first = pool.submit(client.post, path, json=QUESTION, headers=headers)
        try:
            assert started.wait(5)
            assert client.post(path, json=QUESTION, headers=headers).status_code == 429
            assert len(calls) == 1
        finally:
            release.set()
        assert first.result().is_success
        assert client.post(path, json=QUESTION, headers=headers).is_success
        assert len(calls) == 2
