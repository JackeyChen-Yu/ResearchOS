"""Open-topic creation, scope and approval through the real local workbench API."""

import json

import pytest
from fastapi.testclient import TestClient
from test_library import intercept
from test_phase5_api import start, wait_state
from test_topic_plan import OUTLINE, Transport

from researchos import service
from researchos.api.app import create_app
from researchos.api.preferences import Connection, FileConnectionStore
from researchos.config import Settings
from researchos.providers.topic import TOPIC_POLICY

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def test_topic_requires_live_scope_consent_and_preserves_source_permissions(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    trace = Transport()

    def client(*, catalog: bool):
        settings = Settings(
            _env_file=None,
            researchos_data_dir=tmp_path / "private",
            llm_api_key="mock-chat-token",
            llm_model="test-fixture",
            llm_base_url="https://example.invalid",
            openalex_api_key="mock-catalog" if catalog else "",
            max_tool_calls=4,
            max_model_calls=5,
            max_concurrency=1,
        )
        return TestClient(create_app(settings, runs), base_url="http://127.0.0.1")

    payload = {
        "question": "Topic fixture",
        "mode": "live",
        "topic_study": True,
        "allow_external": True,
        "require_approval": True,
        "publication_dates": ["2024-01-01", "2024-12-31"],
        "paper_sources": ["search_openalex"],
        "max_tools": 16,
        "max_model_calls": 12,
        "max_rounds": 2,
    }
    with client(catalog=True) as api, monkeypatch.context() as patch:
        intercept(patch, trace.handle)
        for invalid in (
            {"mode": "offline"},
            {"mode": "papers"},
            {"output": "literature"},
            {"library_ids": ["a" * 32]},
            {"paper_study": {"identifiers": ["1706.03762"]}},
            {"retrieval": "rrf"},
            {"paper_sort": "citations", "paper_sources": ["search_arxiv"]},
            {"topic_study": "true"},
        ):
            assert api.post("/api/runs", json=payload | invalid).status_code == 422
        unconfirmed = payload | {"allow_external": False}
        assert api.post("/api/runs", json=unconfirmed).status_code == 400
        assert api.get("/api/runs").json() == [] and not trace.roles
        url = start(api, **payload)
        view = wait_state(api, url, {"awaiting_approval", "failed"})
        assert view["status"] == "awaiting_approval" and view["topic_study"] is True
        assert api.get(f"{url}/reading-suggestions").status_code == 409
        tasks = view["plans"][0]["tasks"]
        assert [t["search_intent"] for t in tasks] == [s["intent"] for s in OUTLINE]
        discovery = view["tasks"]["topic-original"]
        assert len(discovery["source_ids"]) == 1 and not discovery["evidence_ids"]
        assert len(view["tasks"]["topic-explore"]["evidence_ids"]) == 1
        assert view["gap"]["suggested_query"]["terms"] == ["unseen", "exception"]
        request = json.loads((runs / view["run_id"] / "request.json").read_bytes())
        assert request["max_tools"] == 4 and request["max_model_calls"] == 5
        assert trace.roles == ["planner", "critic"] and len(trace.searches) == 3

    with client(catalog=False) as api, monkeypatch.context() as patch:
        intercept(patch, trace.handle)
        assert api.post("/api/runs", json=payload).status_code == 422
        approve = {"allow_external": True, "decision": "approve"}
        exported = runs / view["run_id"] / "request.json"
        for change in ({"paper_sources": ["search_arxiv"]}, {"topic_study": False}):
            exported.write_text(json.dumps(request | change), encoding="utf-8")
            rejected = api.post(f"{url}/resume", json=approve)
            assert rejected.status_code == 409 and "检查点" in rejected.text
        exported.write_text(json.dumps(request), encoding="utf-8")
        reply = api.post(f"{url}/resume", json=approve)
        assert reply.status_code == 409 and "资料来源" in reply.text
        assert trace.roles == ["planner", "critic"]
        reply = api.post(f"{url}/resume", json=approve | {"decision": "deny"})
        assert reply.status_code == 202
        final = wait_state(api, url, {"partial", "failed", "completed"})
        assert final["status"] == "partial"
        assert final["tasks"]["topic-original"]["source_ids"] == discovery["source_ids"]
        assert trace.roles == ["planner", "critic", "writer", "verify"]
        assert len(trace.searches) == 3
        preview = api.get(f"{url}/reading-suggestions")
        assert preview.status_code == 200 and preview.headers["cache-control"] == "no-store"
        items = preview.json()
        assert items["run_id"] == view["run_id"] and items["question"] == payload["question"]
        assert len(items["suggestions"]) == 3
        inventory = items["suggestions"] + items["other_candidates"]
        assert len({item["work_id"] for item in inventory}) == len(inventory)
        assert {i for item in inventory for i in item["search_intents"]} == {
            "explore",
            "original",
            "counterexample",
        }
        assert {row["material"] for row in items["suggestions"]} == {"metadata", "abstract"}
        assert not any(row["can_prefill"] for row in items["suggestions"])
        assert "Evidence" not in preview.text and "https://" not in preview.text
        assert trace.roles == ["planner", "critic", "writer", "verify"]
        assert len(trace.searches) == 3
        directory = runs / view["run_id"]
        for changed in ({"project_id": "other"}, {"question": "Other?"}, {"topic_study": False}):
            (directory / "request.json").write_bytes(json.dumps(request | changed).encode())
            assert api.get(f"{url}/reading-suggestions").status_code == 409
        (directory / "request.json").write_bytes(json.dumps(request).encode())
        (directory / "sources.jsonl").write_bytes(b"invalid content")
        broken = api.get(f"{url}/reading-suggestions")
        assert broken.status_code == 409 and "invalid content" not in broken.text


@pytest.mark.parametrize("automatic", [False, True])
def test_topic_pins_citation_sort_to_openalex_with_two_sources_and_no_key(
    tmp_path, monkeypatch, automatic
):
    trace = Transport()
    store = FileConnectionStore(tmp_path / ".connection.json")
    store.write(
        Connection(
            provider="compatible",
            base_url="https://example.invalid",
            model="test-fixture",
            api_key="mock-chat-token",
            arxiv_enabled=True,
            openalex_enabled=True,
        )
    )
    settings = Settings(_env_file=None, researchos_data_dir=tmp_path / "private")
    app = create_app(settings, tmp_path / "runs", connection_store=store)

    def check_sort(req):
        if req.method == "GET":
            assert req.url.params["sort"] == "cited_by_count:desc"
            assert "api_key" not in req.url.params
        return trace.handle(req)

    with TestClient(app, base_url="http://127.0.0.1") as api:
        intercept(monkeypatch, check_sort)
        url = start(
            api,
            question="Most cited work?" if automatic else "Topic fixture",
            mode="live",
            topic_study=True,
            paper_sort=None if automatic else "citations",
            allow_external=True,
            publication_dates=["2024-01-01", "2024-12-31"],
            max_tools=1,
            max_model_calls=4,
        )
        view = wait_state(api, url, {"partial", "completed", "failed"})
        assert view["status"] == "partial"
        assert view["paper_sources"] == ["search_openalex"] and view["paper_sort"] == "citations"
        assert trace.searches == ["memory agents"]


def test_topic_recovers_after_queue_handoff_before_first_graph_step(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    settings = Settings(
        _env_file=None,
        researchos_data_dir=tmp_path / "private",
        llm_api_key="mock-chat-token",
        llm_model="test-fixture",
        llm_base_url="https://example.invalid",
        openalex_api_key="mock-catalog",
    )
    trace = Transport()

    def interrupt_start(*args, **kwargs):
        raise ValueError("simulated interruption before first graph step")

    with TestClient(create_app(settings, runs), base_url="http://127.0.0.1") as api:
        intercept(monkeypatch, trace.handle)
        with monkeypatch.context() as patch:
            patch.setattr(service, "drive", interrupt_start)
            url = start(
                api,
                mode="live",
                topic_study=True,
                allow_external=True,
                paper_sources=["search_openalex"],
                publication_dates=["2024-01-01", "2024-12-31"],
                max_tools=1,
                max_model_calls=4,
            )
            view = wait_state(api, url, {"incomplete"})
        assert view["topic_policy"] == TOPIC_POLICY and not trace.roles
        assert api.post(f"{url}/resume", json={"allow_external": True}).status_code == 202
        final = wait_state(api, url, {"partial", "failed", "completed"})
        assert final["status"] == "partial"
        assert trace.searches == ["memory agents"]
        assert trace.roles == ["planner", "critic", "writer", "verify"]
