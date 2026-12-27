import json
import os
import stat
import sys
import time
from datetime import date
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_phase2_live import LEFT_WORK, output, planned_task

from researchos.api.app import DESKTOP_HEADER, create_app
from researchos.api.preferences import CONNECTION_FILE, Connection, FileConnectionStore, Preferences
from researchos.config import Settings
from researchos.desktop import desktop_settings

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def test_desktop_discovers_external_weights_without_installing_them(tmp_path):
    base = Settings(_env_file=None, embedding_model_dir=None, reranker_model_dir=None)
    data = tmp_path / "Application Support" / "ResearchOS"
    current = desktop_settings(base, data)
    assert current.embedding_model_dir == data / "models/multilingual-e5-small"
    assert current.reranker_model_dir == data / "models/mmarco-minilm"
    assert current.researchos_data_dir == data and not data.exists()
    assert base.embedding_model_dir is base.reranker_model_dir is None
    custom = tmp_path / "other-weights"
    configured = base.model_copy(update={"embedding_model_dir": custom})
    assert desktop_settings(configured, data).embedding_model_dir == custom


def test_desktop_counts_queued_and_active_jobs_only(tmp_path):
    from concurrent.futures import Future

    from researchos.api.jobs import Jobs

    jobs = Jobs(tmp_path)
    try:
        active, pending, done, cancelled = (Future() for _ in range(4))
        active.set_running_or_notify_cancel()
        done.set_result(None)
        cancelled.cancel()
        jobs.running.update(active=active, pending=pending, done=done, cancelled=cancelled)
        assert jobs.pending_count() == 2
        active.set_result(None)
        pending.cancel()
        assert jobs.pending_count() == 0
    finally:
        jobs.running.clear()
        jobs.close()


def test_desktop_watchdog_waits_for_launcher_without_pinning_windows_pipe(monkeypatch):
    from researchos import desktop

    read_fd, write_fd = os.pipe()
    server = SimpleNamespace(should_exit=False)
    with os.fdopen(read_fd, "rb", buffering=0) as source:
        monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform=sys.platform, stdin=source))
        worker = Thread(target=desktop.DesktopServer.watch_launcher, args=(server,), daemon=True)
        try:
            worker.start()
            if sys.platform == "win32":
                deadline = time.monotonic() + 2
                while os.get_blocking(read_fd) and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert not os.get_blocking(read_fd)
            assert worker.is_alive() and not server.should_exit
        finally:
            os.close(write_fd)
            worker.join(timeout=3)
        assert server.should_exit and not worker.is_alive()


def test_desktop_bootstrap_protects_routes_without_bundled_archives(tmp_path):
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "assets" / "test.js").write_text("console.log('ready')", encoding="utf-8")
    (web / "index.html").write_text("<title>ResearchOS</title>", encoding="utf-8")
    app = create_app(
        Settings(_env_file=None, researchos_data_dir=tmp_path),
        tmp_path / "runs",
        web,
        desktop_token="test-desktop-token",
    )
    with TestClient(app, base_url="http://127.0.0.1:1234") as client:
        assert client.get("/").status_code == 403
        assert client.get("/assets/test.js").status_code == 403
        assert (
            client.get("/api/config", headers={DESKTOP_HEADER: "test-desktop-token"}).status_code
            == 403
        )
        assert client.get("/api/activity").status_code == 403
        assert client.get("/", headers={DESKTOP_HEADER: "other"}).status_code == 403
        response = client.get("/", headers={DESKTOP_HEADER: "test-desktop-token"})
        assert response.status_code == 200
        assert "HttpOnly" in response.headers["Set-Cookie"]
        assert "SameSite=strict" in response.headers["Set-Cookie"]
        assert response.headers["Cache-Control"] == "no-store"
        assert client.get("/assets/test.js").status_code == 200
        assert client.get("/api/config").json()["desktop"] is True
        activity = client.get("/api/activity")
        assert activity.json() == {"pending_runs": 0}
        assert activity.headers["cache-control"] == "no-store"
        assert (
            client.get("/api/config", headers={"Origin": "https://example.org"}).status_code == 403
        )
        assert client.get("/api/evaluations").status_code == 404


def test_desktop_settings_import_and_reload_without_exposing_secrets(tmp_path):
    legacy = Settings(
        _env_file=None,
        llm_base_url="https://api.deepseek.com",
        llm_model="deepseek-flash",
        llm_api_key="old-fixture-secret",
    )
    path = tmp_path / CONNECTION_FILE
    store = FileConnectionStore(path)
    with TestClient(
        create_app(legacy, tmp_path / "runs", connection_store=store),
        base_url="http://127.0.0.1",
    ) as client:
        profile = client.get("/api/preferences").json()
        assert profile["legacy_available"] and not profile["has_key"]
        stale = client.post(
            "/api/preferences/import", headers={"X-ResearchOS-Connection": "0" * 32}
        )
        assert stale.status_code == 409 and stale.headers["X-ResearchOS-Connection-Stale"] == "1"
        assert not path.exists()
        imported = client.post(
            "/api/preferences/import", headers={"X-ResearchOS-Connection": profile["revision"]}
        )
        assert imported.json()["has_key"]
        revision = imported.json()["revision"]
        assert revision != profile["revision"]
        assert "old-fixture-secret" not in imported.text
        duplicate = client.post("/api/preferences/import")
        assert (
            duplicate.status_code == 409
            and "X-ResearchOS-Connection-Stale" not in duplicate.headers
        )
    assert "revision" not in json.loads(path.read_text(encoding="utf-8"))
    assert stat.S_ISREG(path.lstat().st_mode)
    if sys.platform != "win32":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with TestClient(
        create_app(legacy, tmp_path / "runs", connection_store=FileConnectionStore(path)),
        base_url="http://127.0.0.1",
    ) as client:
        profile = client.get("/api/preferences")
        assert profile.json()["has_key"] and not profile.json()["legacy_available"]
        assert profile.json()["revision"] != revision
        assert "old-fixture-secret" not in profile.text
        assert store.read().api_key.get_secret_value() == "old-fixture-secret"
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
        create_app(legacy, tmp_path / "runs", connection_store=FileConnectionStore(path)),
        base_url="http://127.0.0.1",
    ) as client:
        profile = client.get("/api/preferences").json()
        assert not profile["legacy_available"] and not profile["has_key"]
        assert profile["model"] == "other"
        assert client.get("/api/runs").json() == []


def test_connection_revision_guards_edits_and_all_checks(tmp_path, monkeypatch):
    factory = httpx.Client
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr(
        httpx, "Client", lambda **kw: factory(transport=httpx.MockTransport(respond), **kw)
    )
    store = FileConnectionStore(tmp_path / CONNECTION_FILE)
    store.write(Connection(api_key="first-fixture", model="fixture-model"))
    settings = Settings(_env_file=None, researchos_data_dir=tmp_path)
    app = create_app(settings, tmp_path / "runs", connection_store=store)
    path = "/api/preferences"
    header = "X-ResearchOS-Connection"
    with TestClient(app, base_url="http://127.0.0.1") as client:
        before = client.get(path).json()
        assert UUID(before["revision"]).version == 4
        stale = {header: before["revision"]}
        data = {"model": before["model"], "api_key": "second-fixture"}
        updated = client.put(path, json=data, headers=stale).json()
        current = {header: updated["revision"]}
        assert updated["revision"] != before["revision"]
        assert updated == {**before, "revision": updated["revision"]}
        for replacement in ({}, {"api_key": "third-fixture", "openalex_key": "source-fixture"}):
            rejected = client.put(path, json=replacement, headers=stale)
            assert rejected.status_code == 409 and "连接设置已变化" in rejected.json()["detail"]
            assert rejected.headers["X-ResearchOS-Connection-Stale"] == "1"
        for kind in ("models", "research", "arxiv", "openalex"):
            rejected = client.post(f"{path}/check/{kind}", headers=stale)
            assert rejected.status_code == 409
            assert rejected.headers["X-ResearchOS-Connection-Stale"] == "1"
        for invalid in ("", "a" * 31, "A" * 32, "a" * 33):
            assert client.put(path, json={}, headers={header: invalid}).status_code == 422
        assert not requests and client.get(path).json() == updated
        assert client.post(f"{path}/check/models", headers=current).is_success
        assert (
            len(requests) == 1 and requests[0].headers["Authorization"] == "Bearer second-fixture"
        )
        repeated = client.put(path, json=data, headers=current).json()
        assert repeated["revision"] != updated["revision"]
    assert store.read() == Connection(api_key="second-fixture", model="fixture-model")


def test_connection_settings_reuse_the_checked_snapshot(tmp_path):
    preferences = Preferences(
        Settings(_env_file=None), FileConnectionStore(tmp_path / CONNECTION_FILE)
    )
    preferences.save(Connection(api_key="first-fixture", model="first"))
    revision = preferences.public()["revision"]
    snapshot = preferences.current(revision)
    preferences.save(Connection(api_key="second-fixture", model="second"))
    original = preferences.settings(snapshot)
    assert (
        original.llm_model == "first" and original.llm_api_key.get_secret_value() == "first-fixture"
    )
    with pytest.raises(HTTPException) as conflict:
        preferences.settings(revision=revision)
    assert conflict.value.status_code == 409
    assert preferences.settings(revision=preferences.public()["revision"]).llm_model == "second"


def test_failed_connection_save_keeps_previous_settings(tmp_path, monkeypatch):
    path = tmp_path / CONNECTION_FILE
    store = FileConnectionStore(path)
    original = Connection(api_key="first-fixture-secret", openalex_key="openalex-fixture-secret")
    store.write(original)
    preferences = Preferences(Settings(_env_file=None), store)
    before = preferences.public()

    def fail_replace(self, target):
        raise OSError("simulated write failure")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(RuntimeError, match="无法保存本地连接配置"):
        store.write(Connection(api_key="second-fixture-secret"))
    with pytest.raises(HTTPException) as failure:
        preferences.save(Connection(api_key="second-fixture-secret"))
    assert failure.value.status_code == 503
    assert preferences.public() == before and preferences.current() == original
    assert store.read() == original
    assert list(tmp_path.iterdir()) == [path]


def test_connection_store_rejects_symbolic_links(tmp_path, monkeypatch):
    original = tmp_path / "original.json"
    FileConnectionStore(original).write(Connection(api_key="fixture-secret"))
    original.chmod(0o644)
    original_mode = stat.S_IMODE(original.stat().st_mode)
    original_data = original.read_bytes()
    link = tmp_path / CONNECTION_FILE
    try:
        link.symlink_to(original)
    except OSError as exc:
        if sys.platform != "win32" or exc.winerror != 1314:
            raise
        # Non-admin Windows may forbid symlink creation. Mark an otherwise
        # readable file as a reparse point and require refusal.
        link.write_bytes(original_data)
        lstat = Path.lstat

        def reparse_info(path):
            info = lstat(path)
            if path != link:
                return info
            attributes = info.st_file_attributes | stat.FILE_ATTRIBUTE_REPARSE_POINT
            return os.stat_result(info, {"st_file_attributes": attributes})

        monkeypatch.setattr(Path, "lstat", reparse_info)

    with pytest.raises(RuntimeError, match="无法读取已保存的连接配置"):
        FileConnectionStore(link).read()
    assert stat.S_IMODE(original.stat().st_mode) == original_mode
    assert original.read_bytes() == original_data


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
    store = FileConnectionStore(tmp_path / CONNECTION_FILE)
    store.write(
        Connection(
            api_key="fixture-key",
            model="fixture-model",
            arxiv_enabled=False,
            openalex_enabled=True,
        )
    )
    settings = Settings(_env_file=None)
    with TestClient(
        create_app(settings, tmp_path / "runs", connection_store=store),
        base_url="http://127.0.0.1",
    ) as client:
        started = client.post(
            "/api/runs",
            json={
                "question": "近三个月有关记忆方面的 agent 论文"
                if relative
                else "最近最热门的 agent 论文",
                "mode": "papers",
                "allow_external": True,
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
