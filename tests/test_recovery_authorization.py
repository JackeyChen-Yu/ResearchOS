"""Exercise both sides of the local queue without starting a model or a network request."""

import json
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient
from test_pdf_research import pdf

from researchos.api.app import create_app
from researchos.api.jobs import Jobs
from researchos.config import Settings
from researchos.contracts import Request, StudyPaper
from researchos.persistence.library import Library, LibraryPaper
from researchos.persistence.run import RunStore
from researchos.service import drive_study, resume_run
from researchos.storage import write_json

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
LIVE = {"question": "Local fixture", "mode": "live", "allow_external": True}
STUDY = {"paper_study": {"identifiers": ["2401.00789v1"]}}


@pytest.fixture
def desk(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    queue = []
    monkeypatch.setattr(Jobs, "_submit", lambda self, d, s, job: queue.append(job))
    monkeypatch.setattr("researchos.service.drive", lambda *a, **kw: pytest.fail("graph started"))
    monkeypatch.setattr(
        "researchos.service.drive_study", lambda *a, **kw: pytest.fail("study started")
    )

    def config(**limits):
        return Settings(
            _env_file=None,
            researchos_data_dir=tmp_path / "data",
            llm_model="test-fixture",
            llm_base_url="https://example.invalid",
            llm_api_key="offline-only",
            **limits,
        )

    def client(**limits):
        return TestClient(create_app(config(**limits), runs), base_url="http://127.0.0.1")

    with client(max_model_calls=12, max_tool_calls=8, max_estimated_tokens=125_000) as api:
        created = api.post("/api/runs", json=LIVE | STUDY | {"max_rounds": 5})
        assert created.status_code == 202
        folder = runs / created.json()["run_id"]
    queue.clear()
    return folder, client, queue, config


def post_resume(api, directory, **data):
    return api.post(f"/api/runs/{directory.name}/resume", json=data)


@pytest.mark.parametrize(
    "patch",
    [
        {"mode": "offline", "paper_study": None},
        {"max_model_calls": 4},
        {"question": "Another question"},
        {"project_id": "another-project"},
        {"paper_study": {"identifiers": ["2401.00789v2"]}},
    ],
)
def test_approval_uses_the_same_request_as_the_worker(desk, patch):
    directory, client, queue, config = desk
    path = directory / "request.json"
    saved = json.loads(path.read_bytes())
    write_json(path, saved | patch)
    with client() as api:
        result = post_resume(api, directory, allow_external=patch.get("mode") != "offline")
        assert result.status_code == 409 and "检查点" in result.text
        assert saved["question"] not in result.text and not queue
    with pytest.raises(ValueError, match="检查点"):
        resume_run(directory.name, directory.parent, config())


def test_request_change_after_enqueue_cannot_reuse_approval(desk):
    directory, client, queue, _ = desk
    with client() as api:
        assert post_resume(api, directory).status_code == 400
        assert post_resume(api, directory, allow_external=True).status_code == 202
    path = directory / "request.json"
    changed = json.loads(path.read_bytes()) | {"max_model_calls": 13}
    with closing(RunStore(directory / "run.sqlite3")) as store:
        store.put("request", changed)
    write_json(path, changed)
    with pytest.raises(ValueError, match="请求已变化"):
        queue.pop()()


def test_disabled_lookup_rejected_but_previously_resolved_study_only_needs_local_pdf(desk):
    directory, client, queue, _ = desk
    path = directory / "request.json"
    recorded = json.loads(path.read_bytes())
    recorded["paper_study"]["sources"] = ["search_openalex"]
    write_json(path, recorded)
    with closing(RunStore(directory / "run.sqlite3")) as store:
        store.put("request", recorded)
    with client() as api:
        result = post_resume(api, directory, allow_external=True)
        assert result.status_code == 409 and "资料来源" in result.text and not queue

        # The original export predates acquisition. A new library ID is only
        # legitimate if both the ordered study list and the digest agree.
        source = StudyPaper(
            identifier=recorded["paper_study"]["identifiers"][0],
            library_id="a" * 32,
            status="local",
            sha256="b" * 64,
        )
        with closing(RunStore(directory / "run.sqlite3")) as store:
            store.put_many(
                {
                    "request": recorded | {"library_ids": [source.library_id]},
                    "study_papers": [source.model_dump(mode="json")],
                    "pdf_versions": {source.library_id: "c" * 64},
                }
            )
        assert post_resume(api, directory, allow_external=True).status_code == 409
        with closing(RunStore(directory / "run.sqlite3")) as store:
            store.put("pdf_versions", {source.library_id: source.sha256})
        assert post_resume(api, directory, allow_external=True).status_code == 202
        assert len(queue) == 1


def missing_report(directory, settings):
    # Exercise the acquisition-only archive rather than manufacturing a partial ledger.
    with closing(RunStore(directory / "run.sqlite3")) as store:
        data = json.loads(store.get("request"))
        data["paper_study"]["sources"] = []
        request = Request.model_validate(data)
        store.put("request", data)
        write_json(directory / "request.json", data)
        with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("network"))) as http:
            drive_study(directory, store, request, settings, http)
    library = Library(settings.researchos_data_dir)
    paper = library.add(LibraryPaper(title="Alpha", arxiv_id="2401.00789v1"))
    library.put_pdf(pdf("Alpha feedback"), paper_id=paper.id)


@pytest.mark.parametrize(
    "limit",
    [
        {"max_model_calls": 4},
        {"max_tool_calls": 2},
        {"max_estimated_tokens": 48_000},
        {"max_concurrency": 1},
        {"max_active_seconds": 30},
    ],
)
def test_lower_service_limits_block_recovery_and_continuation_without_spending(desk, limit):
    directory, client, queue, config = desk
    with client(**limit) as api:
        result = post_resume(api, directory, allow_external=True)
        assert result.status_code == 409 and "预算" in result.text
        with pytest.raises(ValueError, match="预算"):
            resume_run(directory.name, directory.parent, config(**limit))
        missing_report(directory, config())
        result = api.post(
            f"/api/runs/{directory.name}/continue-study",
            json={"allow_external": True, "choices": {}},
        )
        assert result.status_code == 409 and "预算" in result.text
        assert not queue


def test_continuation_rechecks_both_request_and_list_of_missing_works(desk):
    directory, client, queue, config = desk
    missing_report(directory, config())
    with client() as api:
        result = api.post(
            f"/api/runs/{directory.name}/continue-study",
            json={"allow_external": True, "choices": {}},
        )
        assert result.status_code == 202
    path = directory / "report.json"
    report = json.loads(path.read_bytes())
    report["study_papers"][0]["identifier"] = "2401.00789v2"
    write_json(path, report)
    with pytest.raises(ValueError, match="论文清单"):
        queue.pop()()


def test_desktop_rounds_are_defaults_while_tool_and_model_limits_are_caps(desk):
    directory, client, queue, _ = desk
    with client(max_tool_calls=2, max_model_calls=4, max_rounds=1) as api:
        limits = api.get("/api/config").json()
        assert limits["default_rounds"] == 4 and limits["round_limit"] == 6
        for mode in ({}, {"topic_study": True}, STUDY):
            reply = api.post("/api/runs", json=LIVE | mode | {"max_tools": 8, "max_model_calls": 9})
            assert reply.status_code == 202
            path = directory.parent / reply.json()["run_id"] / "request.json"
            request = Request.model_validate_json(path.read_bytes())
            assert (request.max_tools, request.max_model_calls, request.max_rounds) == (2, 4, 4)
        explicit = LIVE | {"max_tools": 1, "max_model_calls": 4, "max_rounds": 1}
        reply = api.post("/api/runs", json=explicit)
        path = directory.parent / reply.json()["run_id"] / "request.json"
        request = Request.model_validate_json(path.read_bytes())
        assert (request.max_tools, request.max_model_calls, request.max_rounds) == (1, 4, 1)
    queue.clear()
    with client(max_rounds=1) as api:
        assert post_resume(api, directory, allow_external=True).status_code == 202
    assert len(queue) == 1
