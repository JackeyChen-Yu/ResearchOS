"""Acquisition-only archives grant permission to preview a first PDF, never to chat."""

import json
from contextlib import closing

import pytest
from test_library import app_client, intercept
from test_paper_study import ALPHA, BETA, add_alpha
from test_pdf_research import model_contract, pdf
from test_phase5_api import start, wait_state

from researchos.api.jobs import Jobs
from researchos.persistence.library import Library, LibraryPaper, PaperEdit
from researchos.persistence.run import RunStore
from researchos.storage import write_json

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
ACCESS = "X-ResearchOS-Report-Access"
STAMP = "X-ResearchOS-Study-Selection"


@pytest.fixture
def empty(tmp_path, monkeypatch, request):
    roles = []
    library = Library(tmp_path / "data")
    with app_client(tmp_path) as api:
        intercept(monkeypatch, model_contract(roles))
        url = start(
            api,
            mode="live",
            question="Compare feedback",
            allow_external=True,
            max_model_calls=8,
            paper_study={"identifiers": getattr(request, "param", [ALPHA]), "sources": []},
        )
        state = wait_state(api, url, {"insufficient_evidence"})
        folder = tmp_path / "runs" / state["run_id"]
        assert not roles and state["usage"]["model_calls"] == 0
        yield api, url, folder, library, roles


def add_beta(library):
    paper = library.add(LibraryPaper(title="Beta", arxiv_id=BETA + "v1"))
    return library.put_pdf(pdf("Beta feedback methods"), paper_id=paper.id)


@pytest.mark.parametrize("empty", [[ALPHA], [ALPHA, BETA]], indirect=True)
def test_attach_first_pdf_without_granting_permission_for_chat(empty):
    api, url, folder, library, roles = empty
    before = api.get(url + "/report")
    assert before.headers[ACCESS] == "continue-only"
    assert "X-ResearchOS-Report-Digest" not in before.headers
    assert api.get(url + "/study-sources").json() == []
    answer = api.post(
        url + "/conversation",
        json={"revision": "0", "question": "Scope?", "allow_external": True},
    )
    assert answer.status_code == 409
    first = add_alpha(library)
    if len(before.json()["study_papers"]) > 1:
        add_beta(library)
    source = api.get(url + "/study-sources")
    data = {"choices": {first.id: first.pdf_sha256}, "reviewed_sha256": source.headers[STAMP]}
    assert api.post(url + "/continue-study", json=data).status_code == 400
    assert not roles
    response = api.post(url + "/continue-study", json=data | {"allow_external": True})
    assert response.status_code == 202 and response.json()["run_id"] == folder.name
    state = wait_state(api, url, {"completed", "partial", "failed"})
    assert state["status"] in ("completed", "partial"), state
    assert roles == ["planner", "critic", "writer", "verify"]
    current = api.get(url + "/report")
    assert current.headers[ACCESS] == "interactive"
    assert current.json()["library_titles"] == ["Alpha"]
    assert all(paper["status"] == "missing" for paper in current.json()["study_papers"][1:])
    assert api.get(url + "/previous-study-report").json() == before.json()


@pytest.mark.parametrize("empty", [[ALPHA, BETA]], indirect=True)
def test_frozen_candidates_cannot_change_before_or_after_confirmation(empty, monkeypatch):
    api, url, folder, library, roles = empty
    first = add_alpha(library)
    source = api.get(url + "/study-sources")
    body = {
        "choices": {first.id: first.pdf_sha256},
        "allow_external": True,
        "reviewed_sha256": source.headers[STAMP],
    }
    queue = []
    monkeypatch.setattr(Jobs, "_submit", lambda self, d, s, job: queue.append(job))
    assert api.post(url + "/continue-study", json=body | {"choices": {}}).status_code == 409
    library.edit(first.id, PaperEdit(title="New title"))
    assert api.post(url + "/continue-study", json=body).status_code == 409
    assert not queue
    # Legacy {} accepts precisely the matching list present when the request is queued.
    legacy = {"choices": {}, "allow_external": True}
    assert api.post(url + "/continue-study", json=legacy).status_code == 202
    add_beta(library)
    with pytest.raises(ValueError, match="变化"):
        queue.pop()()
    assert api.post(url + "/continue-study", json=legacy).status_code == 202
    (folder / "events.jsonl").write_bytes(b"")
    with pytest.raises(ValueError, match="核对"):
        queue.pop()()
    assert not roles


def test_incomplete_or_foreign_acquisition_does_not_grant_attachment(empty, monkeypatch):
    api, url, folder, library, roles = empty
    first = add_alpha(library)
    queue = []
    monkeypatch.setattr(Jobs, "_submit", lambda self, d, s, job: queue.append(job))

    def denied():
        assert api.get(url + "/report").headers.get(ACCESS) not in ("interactive", "continue-only")
        assert api.get(url + "/study-sources").status_code == 409
        reply = api.post(
            url + "/continue-study",
            json={"choices": {first.id: first.pdf_sha256}, "allow_external": True},
        )
        assert reply.status_code == 409
        assert not queue and not roles

    for filename in ("plan_versions.json", "events.jsonl", "snapshots.jsonl", "task_results.json"):
        file = folder / filename
        raw = file.read_bytes()
        file.unlink()
        denied()
        file.write_bytes(raw)
    file = folder / "report.json"
    original = json.loads(file.read_bytes())
    write_json(file, original | {"title": "changed"})
    denied()
    write_json(file, original)
    public = folder / "request.json"
    request = json.loads(public.read_bytes())
    for field in ("user_id", "project_id"):
        for absent in (True, False):
            changed = dict(request)
            if absent:
                del changed[field]
            else:
                changed[field] = "another"
            write_json(public, changed)
            with closing(RunStore(folder / "run.sqlite3")) as store:
                store.put("request", changed)
            denied()
    write_json(public, request)
    with closing(RunStore(folder / "run.sqlite3")) as store:
        store.put("request", request)
    assert api.get(url + "/report").headers[ACCESS] == "continue-only"
    (folder / "run.sqlite3").unlink()
    denied()


def test_partial_publication_requires_original_claims_and_plan_for_continuation(
    tmp_path, monkeypatch
):
    library = Library(tmp_path / "data")
    add_alpha(library)
    roles = []
    with app_client(tmp_path) as api:
        intercept(monkeypatch, model_contract(roles))
        url = start(
            api,
            mode="live",
            question="Compare feedback",
            allow_external=True,
            max_model_calls=8,
            paper_study={"identifiers": [ALPHA, BETA], "sources": []},
        )
        state = wait_state(api, url, {"partial"})
        folder = tmp_path / "runs" / state["run_id"]
        beta = add_beta(library)
        source = api.get(url + "/study-sources")
        body = {
            "choices": {beta.id: beta.pdf_sha256},
            "allow_external": True,
            "reviewed_sha256": source.headers[STAMP],
        }
        queue = []
        monkeypatch.setattr(Jobs, "_submit", lambda self, d, s, job: queue.append(job))
        for filename in ("plan_versions.json", "report.json"):
            file = folder / filename
            saved = file.read_bytes()
            payload = json.loads(saved)
            if filename == "report.json":
                payload["summary_claims"][0]["text"] = "PRIVATE"
            else:
                payload[0]["tasks"][0]["objective"] = "PRIVATE"
            assert api.post(url + "/continue-study", json=body).status_code == 202
            write_json(file, payload)
            assert api.get(url + "/study-sources").status_code == 409
            assert api.post(url + "/continue-study", json=body).status_code == 409
            with pytest.raises(ValueError):
                queue.pop()()
            assert not queue
            file.write_bytes(saved)
        assert roles == ["planner", "critic", "writer", "verify"]
