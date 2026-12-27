"""Follow-up receipts are local identifiers. Only one provider request per send."""

import json
from uuid import uuid4

import httpx
import pytest
from test_conversation_api import KEY, intercept, run, workbench
from test_phase2_live import output

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
HEADER = "X-ResearchOS-Followup"


@pytest.mark.parametrize("mode", ["live", "papers"])
def test_receipt_bound_to_saved_turn_and_kept_out_of_model_history(tmp_path, monkeypatch, mode):
    folder, url = run(tmp_path, mode)
    first, second = uuid4().hex, uuid4().hex
    attempts = []

    def respond(request):
        attempts.append(request)
        assert HEADER not in request.headers
        for item in (first, second, "receipt", "input_tokens", "output_tokens", KEY):
            assert item.encode() not in request.content
        result = output({"answer": "Excerpt", "citations": [1]}).json()
        if len(attempts) == 2:
            result["usage"] = {"prompt_tokens": 1}
        return httpx.Response(200, json=result)

    intercept(monkeypatch, respond)
    payload = {"revision": "0", "question": "Check " + KEY, "allow_external": True}
    with workbench(tmp_path) as client:
        headers = {HEADER: first}
        assert client.post(url, json=payload, headers=headers).status_code == 200
        saved = client.get(url).json()
        turn = saved["turns"][0]
        assert turn["receipt"] == first
        assert (turn["input_tokens"], turn["output_tokens"]) == (20, 10)
        assert KEY not in str(saved)
        # Even attaching an old receipt to a current revision must not resend.
        for revision in ("0", saved["revision"]):
            payload["revision"] = revision
            assert client.post(url, json=payload, headers=headers).status_code == 409
        assert len(attempts) == 1
        # Repeating the same question is valid after a separate explicit send.
        reply = client.post(url, json=payload, headers={HEADER: second}).json()
        assert [t["receipt"] for t in reply["turns"]] == [first, second]
        assert not {"input_tokens", "output_tokens"}.intersection(reply["turns"][1])
        assert client.get(url).json() == reply
        assert json.loads((folder / "conversation.json").read_bytes()) == reply
        cleared = client.delete(url, params={"revision": reply["revision"]})
        assert (
            not cleared.json()["turns"] and first not in (folder / "conversation.json").read_text()
        )
        assert client.post(url, json=payload, headers=headers).status_code == 409
    assert len(attempts) == 2


def test_timeout_and_invalid_receipts_do_not_create_a_turn(tmp_path, monkeypatch):
    folder, url = run(tmp_path, "live")
    attempts = []

    def respond(request):
        attempts.append(request)
        raise httpx.ReadTimeout("test timeout")

    intercept(monkeypatch, respond)
    payload = {"revision": "0", "question": "Why?", "allow_external": True}
    with workbench(tmp_path) as client:
        for invalid in ("private", "A" * 32, "0" * 31, "1" * 33):
            assert client.post(url, json=payload, headers={HEADER: invalid}).status_code == 422
        assert not attempts
        response = client.post(url, json=payload, headers={HEADER: uuid4().hex})
        assert response.status_code == 504 and "可能已计费" in response.json()["detail"]
        assert len(attempts) == 1
        assert client.get(url).json()["turns"] == []
        assert not (folder / "conversation.json").exists()


def test_duplicate_receipt_in_damaged_file_blocks_new_request(tmp_path, monkeypatch):
    folder, url = run(tmp_path, "live")
    path = folder / "conversation.json"
    turn = dict(
        question="q",
        answer="a",
        citations=[],
        context_turns=0,
        model="fixture",
        receipt=uuid4().hex,
    )
    raw = json.dumps({"revision": "1", "turns": [turn, turn]}).encode()
    path.write_bytes(raw)
    intercept(monkeypatch, lambda _: pytest.fail("unexpected model request"))
    with workbench(tmp_path) as client:
        payload = {"revision": "1", "question": "Check", "allow_external": True}
        assert client.get(url).status_code == 500
        assert client.post(url, json=payload).status_code == 500
        assert path.read_bytes() == raw
