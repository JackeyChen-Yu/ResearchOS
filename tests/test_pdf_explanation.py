"""No real library, model request or private configuration."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest
from test_library import HEADERS, KEY, PDF, ROOT, app_client, intercept

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
QUERY = {"page": 1, "text": "local passage", "question": "解释", "allow_external": True}
REPLY = {"choices": [{"finish_reason": "stop", "message": {"content": "示例"}}]}
USAGE = {"X-ResearchOS-Usage": "1"}


def imported(client):
    item = client.post(ROOT + "/import?title=sample", headers=HEADERS, content=PDF).json()
    return f"{ROOT}/{item['id']}/explain", {"X-ResearchOS-PDF": item["pdf_sha256"]}


@pytest.mark.parametrize(
    ("usage", "reported"),
    [
        (None, {}),
        ({"prompt_tokens": 6}, {}),
        ({"prompt_tokens": 6, "completion_tokens": -1}, {}),
        ({"prompt_tokens": 6, "completion_tokens": 2, "total_tokens": 9}, {}),
        ({"prompt_tokens": 6, "completion_tokens": 2}, {"input_tokens": 6, "output_tokens": 2}),
        ({"prompt_tokens": 0, "completion_tokens": 0}, {"input_tokens": 0, "output_tokens": 0}),
    ],
)
def test_usage_is_optional_verified_and_not_sent_as_prompt(tmp_path, monkeypatch, usage, reported):
    sent = []

    def respond(request):
        sent.append(request.content)
        assert "X-ResearchOS-Usage" not in request.headers
        return httpx.Response(200, json={**REPLY, "usage": usage})

    intercept(monkeypatch, respond)
    with app_client(tmp_path) as client:
        path, headers = imported(client)
        expected = {"answer": "示例", "model": "test-model"}
        assert client.post(path, json=QUERY, headers=headers).json() == expected
        result = client.post(path, json=QUERY, headers=headers | USAGE)
        assert result.json() == expected | reported
        assert len(sent) == 2 and sent[0] == sent[1]


def test_timeout_or_invalid_reply_warns_and_never_retries(tmp_path, monkeypatch):
    sent = []

    def respond(request):
        sent.append(request.content)
        if len(sent) == 1:
            raise httpx.ReadTimeout(KEY, request=request)
        if len(sent) == 2:
            return httpx.Response(200, json={"bad": KEY})
        return httpx.Response(200, json=REPLY)

    intercept(monkeypatch, respond)
    with app_client(tmp_path) as client:
        path, headers = imported(client)
        for attempt in (1, 2):
            response = client.post(path, json=QUERY, headers=headers)
            assert response.status_code == 502 and len(sent) == attempt
            assert "可能已计费" in response.text and KEY not in response.text
            if attempt == 1:
                assert "超时" in response.text
        assert client.post(path, json=QUERY, headers=headers).is_success
        assert len(sent) == 3


def test_simultaneous_identical_requests_share_a_guard_until_completion(tmp_path, monkeypatch):
    started, release = Event(), Event()
    sent = []

    def respond(request):
        sent.append(request.content)
        if len(sent) == 1:
            started.set()
            assert release.wait(10)
        return httpx.Response(200, json=REPLY)

    intercept(monkeypatch, respond)
    with app_client(tmp_path) as client, ThreadPoolExecutor(max_workers=1) as pool:
        path, headers = imported(client)
        first = pool.submit(client.post, path, json=QUERY, headers=headers)
        try:
            assert started.wait(5)
            # A second window may use the old API without either optional header.
            duplicate = client.post(path, json=QUERY)
            assert duplicate.status_code == 429 and "正在" in duplicate.text
            assert len(sent) == 1
            different = client.post(path, json={**QUERY, "question": "其他问题"}, headers=headers)
            assert different.is_success
            assert len(sent) == 2
        finally:
            release.set()
        assert first.result().is_success
        assert client.post(path, json=QUERY, headers=headers).is_success
        assert len(sent) == 3
