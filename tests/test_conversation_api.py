import json
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from test_phase2_live import output

from researchos.api.app import create_app
from researchos.api.views import run_header
from researchos.config import Settings
from researchos.contracts import Report, Request, Snapshot
from researchos.evidence.ledger import Ledger
from researchos.persistence.run import RunStore, exclusive_run
from researchos.storage import write_json, write_jsonl

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
KEY = "private-test-credential"
BASELINE = Path(__file__).parent / "fixtures/conversation_report.json"


def run(tmp_path, mode="offline"):
    directory = tmp_path / str(uuid4())
    directory.mkdir()
    write_json(directory / "report.json", {**json.loads(BASELINE.read_bytes()), "mode": mode})
    # All fixture excerpts are complete source texts. Rebuild their original
    # citation records so live follow-up tests exercise the verified route.
    report = Report.model_validate_json((directory / "report.json").read_bytes())
    ledger = Ledger()
    for ref in report.references:
        ev, src = ref.evidence, ref.source
        ledger.sources[src.source_id] = src
        ledger.evidence[ev.evidence_id] = ev
        ledger.snapshots[ev.snapshot_id] = Snapshot(
            snapshot_id=ev.snapshot_id,
            source_id=ev.source_id,
            text=ev.exact_span,
            content_hash=src.content_hash,
        )
        assert ledger.verifies(ev.evidence_id)
    for name in ("sources", "snapshots", "evidence"):
        write_jsonl(directory / f"{name}.jsonl", getattr(ledger, name).values())
    request = Request(question=report.question, mode=mode).model_dump(mode="json")
    thread = str(uuid4())
    write_json(directory / "request.json", request)
    write_json(
        directory / "manifest.json",
        {
            "run_id": directory.name,
            "thread_id": thread,
            "status": report.status,
            "stop_reason": report.stop_reason,
            "mode": mode,
        },
    )
    with closing(RunStore(directory / "run.sqlite3")) as store:
        store.put_many({"thread_id": thread, "request": request, "ledger": ledger.snapshot()})
    return directory, f"/api/runs/{directory.name}/conversation"


def workbench(tmp_path):
    settings = Settings(
        _env_file=None,
        llm_base_url="https://api.deepseek.com",
        llm_model="test-chat",
        llm_api_key=KEY,
    )
    return TestClient(create_app(settings, tmp_path), base_url="http://127.0.0.1")


def intercept(monkeypatch, respond):
    original = httpx.Client

    def create(**kwargs):
        assert not kwargs["trust_env"] and not kwargs["follow_redirects"]
        return original(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx, "Client", create)


def test_report_not_advertised_while_publisher_still_holds_the_run(tmp_path):
    directory, _ = run(tmp_path)
    for status in ("running", "completed"):
        write_json(directory / "manifest.json", {"status": status})
        header, _ = run_header(directory, active=True)
        assert header["status"] == "running" and not header["report_ready"]
    header, _ = run_header(directory, active=False)
    assert header["status"] == "completed" and header["report_ready"]


def test_report_chat_survives_restart_is_isolated_and_can_be_reset(tmp_path):
    directory, path = run(tmp_path)
    _, other = run(tmp_path)
    before = (directory / "report.json").read_bytes()
    with workbench(tmp_path) as client:
        initial = client.get(path)
        assert initial.headers["cache-control"] == "no-store"
        assert not initial.json()["turns"]
        question = {"question": "查看引用 3", "revision": initial.json()["revision"]}
        first = client.post(path, json=question).json()
        assert first["turns"][0]["citations"] == [3]
        assert first["turns"][0]["model"] is None
        assert client.get(other).json()["turns"] == []
        assert client.post(path, json=question).status_code == 409
        assert client.delete(path, params={"revision": question["revision"]}).status_code == 409
    with workbench(tmp_path) as client:
        assert client.get(path).json() == first
        next_question = {"question": "它的原文呢？", "revision": first["revision"]}
        second = client.post(path, json=next_question).json()
        assert second["turns"][-1]["context_turns"] == 1
        assert second["turns"][-1]["citations"] == [3]
        cleared = client.delete(path, params={"revision": second["revision"]}).json()
        assert cleared["turns"] == []
        assert cleared["revision"] != initial.json()["revision"]
        assert client.get(path).json() == cleared
        assert "查看引用" not in (directory / "conversation.json").read_text()
        assert (directory / "report.json").read_bytes() == before
        assert client.delete(f"/api/runs/{directory.name}").status_code == 204
        assert not directory.exists() and client.get(path).status_code == 404


def test_pins_are_local_revision_checked_and_cleared_with_history(tmp_path):
    _, path = run(tmp_path)
    with workbench(tmp_path) as client:
        first = client.post(path, json={"question": "引用 1", "revision": "0"}).json()
        data = {"revision": first["revision"], "pinned_turn": 1}
        for invalid in (0, 2, True):
            assert client.patch(path, json={**data, "pinned_turn": invalid}).status_code == 422
        pinned = client.patch(path, json=data).json()
        assert pinned["pinned_turn"] == 1 and pinned["turns"] == first["turns"]
        assert client.patch(path, json=data).status_code == 409
    with workbench(tmp_path) as client:
        assert client.get(path).json() == pinned
        second = client.post(path, json={"question": "局限", "revision": pinned["revision"]}).json()
        assert second["pinned_turn"] == 1
        unpinned = client.patch(
            path, json={"revision": second["revision"], "pinned_turn": None}
        ).json()
        assert unpinned["pinned_turn"] is None and unpinned["turns"] == second["turns"]
        pinned = client.patch(path, json={**data, "revision": unpinned["revision"]}).json()
        cleared = client.delete(path, params={"revision": pinned["revision"]}).json()
        assert cleared["pinned_turn"] is None and not cleared["turns"]


def test_validation_busy_and_damaged_records(tmp_path):
    directory, path = run(tmp_path)
    with workbench(tmp_path) as client:
        original = {"revision": "0", "question": "结论"}
        for change in (
            {"question": "   "},
            {"question": "a" * 2001},
            {"history_limit": 8},
            {"turns": []},
            {"allow_external": "yes"},
        ):
            assert client.post(path, json={**original, **change}).status_code == 422
        with exclusive_run(directory):
            assert client.post(path, json=original).status_code == 409
            assert client.delete(path, params={"revision": "0"}).status_code == 409
        assert not (directory / "conversation.json").exists()
        (directory / "conversation.json").write_text("damaged")
        assert client.post(path, json=original).status_code == 500
        assert (directory / "conversation.json").read_text() == "damaged"
        (directory / "report.json").unlink()
        assert client.get(path).status_code == 409
        assert client.get("/api/runs/invalid/conversation").status_code == 404


@pytest.mark.parametrize("mode", ["live", "papers"])
def test_online_chat_consent_redaction_context_and_conflicts(tmp_path, monkeypatch, mode):
    directory, path = run(tmp_path, mode)
    calls = []

    def respond(request):
        assert str(request.url) == "https://api.deepseek.com/chat/completions"
        assert request.headers["authorization"] == f"Bearer {KEY}"
        assert KEY.encode() not in request.content
        body = json.loads(request.content)
        assert body["thinking"] == {"type": "disabled"} and "tools" not in body
        assert body["response_format"] == {"type": "json_object"}
        calls.append(body["messages"])
        return output({"answer": "第一条记录 " + KEY, "citations": [1, 1]})

    intercept(monkeypatch, respond)
    with workbench(tmp_path) as client:
        data = {"question": "解释第一条记录 " + KEY, "revision": "0"}
        assert client.post(path, json=data).status_code == 400
        assert not calls
        data["allow_external"] = True
        first = client.post(path, json=data)
        assert first.status_code == 200 and KEY not in first.text
        assert first.json()["turns"][0]["citations"] == [1]
        assert first.json()["turns"][0]["model"] == "test-chat"
        assert client.post(path, json=data).status_code == 409
        assert len(calls) == 1
        data.update(question="它有什么局限？", revision=first.json()["revision"])
        second = client.post(path, json=data).json()
        assert second["turns"][-1]["context_turns"] == 1
        assert [m["role"] for m in calls[1]] == ["system", "user", "assistant", "user"]
        assert calls[1][1]["content"] == first.json()["turns"][0]["question"]
        assert json.loads(calls[1][2]["content"])["answer"] == first.json()["turns"][0]["answer"]
        latest = json.loads(calls[1][3]["content"])
        assert latest["question"] == data["question"]
        assert latest["report"]["references"][0]["number"] == 1
        data.update(history_limit=0, revision=second["revision"], question="新话题")
        third = client.post(path, json=data).json()
        assert third["turns"][-1]["context_turns"] == 0
        assert len(calls) == 3 and len(calls[2]) == 2
        assert "解释第一条记录" not in str(calls[2])
        saved = (directory / "conversation.json").read_text()
        assert KEY not in saved and "mock-private-reasoning" not in saved
        assert not (directory / "events.jsonl").exists()


@pytest.mark.parametrize(
    "response",
    [
        output({"answer": "无效引用", "citations": [99]}),
        output({"answer": "不存在的引用 [99]", "citations": [1]}),
        output({"answer": "部分无效的引用【1，99】", "citations": [1]}),
        output({"answer": "无效引用", "citations": [True]}),
        output({"answer": "", "citations": []}),
        output(call="search_arxiv"),
        httpx.Response(503, text=KEY),
    ],
)
def test_model_failure_does_not_append_or_retry(tmp_path, monkeypatch, response):
    directory, path = run(tmp_path, "live")
    calls = []

    def respond(request):
        calls.append(request)
        return response

    intercept(monkeypatch, respond)
    with workbench(tmp_path) as client:
        data = {"question": "证据呢？", "revision": "0", "allow_external": True}
        result = client.post(path, json=data)
        assert result.status_code == 502 and KEY not in result.text
        assert len(calls) == 1
        assert not (directory / "conversation.json").exists()
        assert client.get(path).json() == {"revision": "0", "turns": [], "pinned_turn": None}


@pytest.mark.parametrize("mode", ["live", "papers"])
def test_standalone_reports_can_be_read_but_never_sent(tmp_path, monkeypatch, mode):
    directory = tmp_path / str(uuid4())
    directory.mkdir()
    document = json.loads(BASELINE.read_bytes()) | {"mode": mode}
    write_json(directory / "report.json", document)
    route = f"/api/runs/{directory.name}"
    intercept(monkeypatch, lambda *_: pytest.fail("unverified material reached transport"))
    with workbench(tmp_path) as client:
        preview = client.get(route + "/report")
        assert preview.status_code == 200 and preview.json()["title"] == document["title"]
        assert preview.headers["x-researchos-citations"] == "unverified-standalone"
        assert preview.headers["x-researchos-report-access"] == "read-only"
        copy = client.get(route + "/report?format=json&download=true")
        assert copy.content == (directory / "report.json").read_bytes()
        failed = client.post(
            route + "/conversation",
            json={"revision": "0", "question": "Question", "allow_external": True},
        )
        assert failed.status_code == 409 and not (directory / "conversation.json").exists()


def test_foreign_scope_and_corruption_block_followup_but_do_not_replace_history(
    tmp_path, monkeypatch
):
    directory, route = run(tmp_path, "live")
    intercept(monkeypatch, lambda *_: pytest.fail("foreign study reached transport"))
    original = json.loads((directory / "request.json").read_bytes())
    report = route.removesuffix("conversation") + "report"
    with workbench(tmp_path) as client:
        for edit in ({"user_id": "other"}, {"project_id": "other"}, {"question": "Changed"}):
            write_json(directory / "request.json", original | edit)
            assert client.get(report).headers["x-researchos-report-access"] == "read-only"
            denied = client.post(
                route, json={"revision": "0", "question": "Question", "allow_external": True}
            )
            assert denied.status_code == 409
        write_json(directory / "request.json", original)
        assert client.get(report).headers["x-researchos-report-access"] == "interactive"
        (directory / "evidence.jsonl").write_bytes(b"bad archive")
        assert (
            client.post(
                route, json={"revision": "0", "question": "Question", "allow_external": True}
            ).status_code
            == 409
        )
        assert not (directory / "conversation.json").exists()
