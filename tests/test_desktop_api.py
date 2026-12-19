import json
import time
from datetime import date
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from test_phase2_live import LEFT_WORK, output, planned_task

from researchos.api.app import DESKTOP_HEADER, create_app
from researchos.api.preferences import Connection
from researchos.config import Settings

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def test_desktop_bootstrap_protects_routes_and_exposes_bundled_archive(tmp_path):
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "assets" / "test.js").write_text("console.log('ready')", encoding="utf-8")
    (web / "index.html").write_text("<title>ResearchOS</title>", encoding="utf-8")
    archive_root = Path(__file__).resolve().parents[1] / "examples" / "phase6"
    app = create_app(
        Settings(_env_file=None, researchos_data_dir=tmp_path),
        tmp_path / "runs",
        web,
        desktop_token="test-desktop-token",
        bundled_evaluations=archive_root,
    )
    with TestClient(app, base_url="http://127.0.0.1:1234") as client:
        assert client.get("/").status_code == 403
        assert client.get("/assets/test.js").status_code == 403
        assert (
            client.get("/api/config", headers={DESKTOP_HEADER: "test-desktop-token"}).status_code
            == 403
        )
        assert client.get("/", headers={DESKTOP_HEADER: "other"}).status_code == 403
        response = client.get("/", headers={DESKTOP_HEADER: "test-desktop-token"})
        assert response.status_code == 200
        assert "HttpOnly" in response.headers["Set-Cookie"]
        assert "SameSite=strict" in response.headers["Set-Cookie"]
        assert response.headers["Cache-Control"] == "no-store"
        assert client.get("/assets/test.js").status_code == 200
        assert client.get("/api/config").json()["desktop"] is True
        assert (
            client.get("/api/config", headers={"Origin": "https://example.org"}).status_code == 403
        )
        archives = client.get("/api/evaluations").json()
        assert any(item["id"] == "frozen" and item["bundled"] for item in archives)
        assert client.get("/api/evaluations/frozen").json()["manifest"]["attempts"] == 200


class MockVault:
    def __init__(self):
        self.value = None

    def read(self):
        return self.value

    def write(self, value):
        self.value = value


def test_desktop_settings_import_secrets_and_keep_history_access(tmp_path):
    legacy = Settings(
        _env_file=None,
        llm_base_url="https://api.deepseek.com",
        llm_model="deepseek-flash",
        llm_api_key="old-fixture-secret",
    )
    vault = MockVault()
    with TestClient(
        create_app(legacy, tmp_path / "runs", connection_vault=vault), base_url="http://127.0.0.1"
    ) as client:
        profile = client.get("/api/preferences").json()
        assert profile["legacy_available"] and not profile["has_key"]
        imported = client.post("/api/preferences/import")
        assert imported.json()["has_key"]
        assert "old-fixture-secret" not in imported.text
        assert vault.value.api_key.get_secret_value() == "old-fixture-secret"
        response = client.put(
            "/api/preferences",
            json={
                "provider": "compatible",
                "base_url": "https://other.example/v1",
                "model": "other",
            },
        )
        assert response.is_success and not response.json()["has_key"]
    with TestClient(
        create_app(legacy, tmp_path / "runs", connection_vault=vault), base_url="http://127.0.0.1"
    ) as client:
        assert not client.get("/api/preferences").json()["legacy_available"]
        assert client.get("/api/runs").json() == []


@pytest.mark.parametrize("relative", [False, True])
def test_paper_search_uses_model_and_persists_search_metadata(tmp_path, monkeypatch, relative):
    from researchos.api import app

    class ResearchDate(date):
        @classmethod
        def today(cls):
            return date(2026, 12, 19)

    monkeypatch.setattr(app, "date", ResearchDate)
    client_factory = httpx.Client
    roles = []

    def respond(request):
        if request.url.host == "api.openalex.org":
            if relative:
                assert request.url.params["sort"] == "publication_date:desc"
                assert request.url.params["filter"] == (
                    "from_publication_date:2026-09-19,to_publication_date:2026-12-19"
                )
            else:
                assert request.url.params["sort"] == "cited_by_count:desc"
                assert "from_publication_date:2024-01-01" in request.url.params["filter"]
            assert "authorization" not in request.headers
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            **LEFT_WORK,
                            "publication_date": "2026-11-01" if relative else "2025-01-01",
                            "cited_by_count": 13,
                        }
                    ]
                },
            )
        assert request.url.host == "api.deepseek.com"
        payload = json.loads(request.content)
        system, user = payload["messages"]
        role = system["content"].split("的 ")[1].split("。")[0]
        roles.append(role)
        data = json.loads(user["content"])
        if role == "planner":
            assert "文献清单" in data["交付物"]
            if relative:
                assert data["研究基准日"] == "2026-12-19"
                assert data["发表日期区间"] == ["2026-09-19", "2026-12-19"]
            return output({"version": 1, "tasks": [planned_task("paper", "search_arxiv")]})
        if role == "researcher":
            assert [tool["function"]["name"] for tool in payload["tools"]] == ["search_openalex"]
            return output(call="search_openalex")
        if role == "critic":
            assert data["evidence"][0]["openalex_cited_by_count"] == 13
            if relative:
                assert data["发表日期区间"] == ["2026-09-19", "2026-12-19"]
            return output(
                {
                    "task_id": "paper",
                    "verdict": "supported",
                    "stop_recommendation": True,
                    "support_ids": [data["evidence"][0]["evidence_id"]],
                    "summary": "找到一项候选。",
                }
            )
        if role == "writer":
            return output(
                {
                    "summary_claims": [
                        {
                            "claim_id": "paper-1",
                            "text": "第一份材料观察到改善。",
                            "kind": "fact",
                            "evidence_ids": data["review"]["support_ids"],
                        }
                    ]
                }
            )
        assert role == "verify"
        return output(
            {
                "items": [
                    {
                        "claim_id": "paper-1",
                        "verdict": "supported",
                        "reason": "摘要记录了改善。",
                    }
                ]
            }
        )

    def mock_client(**kwargs):
        return client_factory(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx, "Client", mock_client)
    vault = MockVault()
    vault.write(Connection(api_key="fixture-key", openalex_enabled=True))
    settings = Settings(_env_file=None)
    with TestClient(
        create_app(settings, tmp_path / "runs", connection_vault=vault), base_url="http://127.0.0.1"
    ) as client:
        started = client.post(
            "/api/runs",
            json={
                "question": "近三个月有关记忆方面的 agent 论文"
                if relative
                else "最近最热门的 agent 论文",
                "mode": "papers",
                "allow_external": True,
                "paper_sources": ["search_openalex"],
                "publication_years": None if relative else [2024, 2025],
            },
        )
        assert started.status_code == 202, started.text
        path = "/api/runs/" + started.json()["run_id"]
        for _ in range(160):
            run = client.get(path).json()
            if run["report_ready"] or run["status"] == "failed":
                break
            time.sleep(0.025)
        assert run["status"] == "completed", run
        assert run["remaining"]["rounds"] == 4
        assert run["usage"]["model_calls"] == 5
        assert run["source_count"] == 1
        assert roles == ["planner", "researcher", "critic", "writer", "verify"]
        report = client.get(path + "/report").json()
        assert report["references"][0]["source"]["cited_by_count"] == 13
        if relative:
            assert report["publication_dates"] == ["2026-09-19", "2026-12-19"]
            assert "2026-09-19 至 2026-12-19" in client.get(path + "/report?format=md").text
        assert client.get("/api/runs", params={"q": "agent"}).json()[0]["run_id"] == run["run_id"]
