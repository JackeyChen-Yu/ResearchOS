"""Check connection binding at actual API boundaries, without starting workers or providers."""

from contextlib import closing
from uuid import uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from test_library import app_client
from test_pdf_research import pdf

from researchos.api import conversation, library
from researchos.api.app import create_app
from researchos.api.jobs import Jobs
from researchos.api.preferences import Connection, Preferences
from researchos.config import Settings
from researchos.contracts import ComparisonPaper, ComparisonTable, Report, Request
from researchos.evidence.ledger import Ledger
from researchos.persistence.library import Library, LibraryPaper
from researchos.persistence.run import RunStore
from researchos.storage import write_json, write_jsonl

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
HEADER = "X-ResearchOS-Connection"
STALE = "X-ResearchOS-Connection-Stale"


class MemoryStore:
    profile: Connection | None = None

    def read(self):
        return self.profile

    def write(self, value):
        self.profile = value


def archive(runs, papers):
    parent, paused = (runs / str(uuid4()) for _ in range(2))
    request = Request(question="Fixture", mode="live", library_ids=tuple(p.id for p in papers))
    report = Report(
        title="Fixture",
        question=request.question,
        mode="live",
        status="partial",
        stop_reason="model_budget",
        library_titles=tuple(p.title for p in papers),
        comparison=ComparisonTable(
            papers=tuple(
                ComparisonPaper(library_id=p.id, sha256=p.pdf_sha256, title=p.title, cells={})
                for p in papers
            )
        ),
    )
    for directory, status in ((parent, "partial"), (paused, "awaiting_approval")):
        directory.mkdir(parents=True)
        thread = str(uuid4())
        retriever = {"mode": request.retrieval}
        write_json(directory / "request.json", request.model_dump(mode="json"))
        write_json(
            directory / "manifest.json",
            {
                "status": status,
                "thread_id": thread,
                "mode": request.mode,
                "run_id": directory.name,
                "tools": ["search_local"],
                "retrieval": "library_pdf",
                "retriever": retriever,
                "strategy": request.strategy,
                "stop_reason": report.stop_reason,
                "pdf_index_sha256": "d" * 64,
                "finished_at": "2025-01-01T00:00:00Z",
            },
        )
        with closing(RunStore(directory / "run.sqlite3")) as store:
            store.put_many(
                {
                    "thread_id": thread,
                    "request": request.model_dump(mode="json"),
                    "pdf_versions": {p.id: p.pdf_sha256 for p in papers},
                    "pdf_titles": {p.id: p.title for p in papers},
                    "retriever": retriever,
                    "ledger": Ledger().snapshot(),
                    "pdf_index_sha256": "d" * 64,
                }
            )
    for name in ("sources", "snapshots", "evidence"):
        write_jsonl(parent / f"{name}.jsonl", ())
    write_json(parent / "report.json", report.model_dump(mode="json"))
    return parent.name, paused.name


@pytest.fixture
def desk(tmp_path, monkeypatch):
    root, runs = tmp_path / "data", tmp_path / "runs"
    store = Library(root)
    one = store.put_pdf(pdf("First passage"), title="First")
    two = store.put_pdf(pdf("Other passage"), title="Other")
    empty = store.add(LibraryPaper(title="Missing", doi="10.1234/sample"))
    parent, paused = archive(runs, [one, two])
    cases = {
        "start": ("/api/runs", {"mode": "live", "question": "Research"}),
        "pdf": (
            "/api/runs",
            {
                "mode": "live",
                "question": "Compare papers",
                "library_ids": [one.id, two.id],
                "pdf_versions": {one.id: one.pdf_sha256, two.id: two.pdf_sha256},
                "library_titles": {one.id: one.title, two.id: two.title},
            },
        ),
        "supplement": (f"/api/runs/{parent}/supplement", {"library_id": one.id, "field": "budget"}),
        "resume": (f"/api/runs/{paused}/resume", {"decision": "approve"}),
        "download": (f"/api/library/{empty.id}/download", {}),
        "explain": (
            f"/api/library/{one.id}/explain",
            {"page": 1, "text": "First passage", "question": "Meaning?"},
        ),
        "followup": (f"/api/runs/{parent}/conversation", {"revision": "0", "question": "Why?"}),
    }
    # Reject at every effect boundary. The 418 marker proves the valid request
    # reached the intended hook, without returning fabricated model output.
    seen = []

    def stop(name, model):
        seen.append((name, model))
        raise HTTPException(418, "test boundary")

    def start(self, request, settings, **kwargs):
        kind = "supplement" if request.parent_run_id else "pdf" if request.library_ids else "start"
        stop(kind, settings.llm_model)

    def resume(self, path, d, s, *, authorized_request):
        assert authorized_request.mode == "live" and authorized_request.library_ids
        stop("resume", s.llm_model)

    monkeypatch.setattr(Jobs, "start", start)
    monkeypatch.setattr(Jobs, "resume", resume)
    monkeypatch.setattr(
        library, "download_pdf", lambda client, **kw: stop("download", kw["openalex_key"])
    )
    monkeypatch.setattr(library, "explain_selection", lambda data, s: stop("explain", s.llm_model))
    monkeypatch.setattr(
        conversation, "answer", lambda report, c, d, s: stop("followup", s.llm_model)
    )
    settings = Settings(_env_file=None, researchos_data_dir=root)
    app = create_app(settings, runs, connection_store=MemoryStore())
    with TestClient(app, base_url="http://127.0.0.1") as client:

        def save(name):
            body = {
                "provider": "compatible",
                "base_url": "https://fixture.invalid/v1",
                "api_key": "fixture-local-only",
                "model": name,
                "openalex_enabled": True,
                "openalex_key": name,
            }
            result = client.put("/api/preferences", json=body).raise_for_status().json()
            return result["revision"]

        previous = save("previous")
        current = save("current")
        assert previous != current
        yield client, cases, previous, current, seen


def test_stale_or_invalid_binding_stops_every_external_action(desk):
    client, cases, previous, _, seen = desk
    for name, (route, payload) in cases.items():
        body = dict(payload, allow_external=True)
        stale = client.post(route, json=body, headers={HEADER: previous})
        assert stale.status_code == 409 and stale.headers.get(STALE) == "1", name
        assert previous not in stale.text
        invalid = client.post(route, json=body, headers={HEADER: "bad"})
        assert invalid.status_code == 422, name
    assert seen == []
    assert client.get(cases["followup"][0]).json()["revision"] == "0"


@pytest.mark.parametrize("legacy", [False, True])
def test_bound_and_legacy_requests_reach_the_same_effect_boundaries(desk, legacy):
    client, cases, _, current, seen = desk
    headers = {} if legacy else {HEADER: current}
    for name, (route, payload) in cases.items():
        response = client.post(route, json=dict(payload, allow_external=True), headers=headers)
        assert response.status_code == 418, (name, response.text)
    assert seen == [(name, "current") for name in cases]


def test_settings_change_after_approval_does_not_switch_the_queued_model(desk, monkeypatch):
    client, cases, _, current, seen = desk
    read = Preferences.current

    def rotate(self, revision=None):
        snapshot = read(self, revision)
        if revision == current:
            self.save(snapshot.model_copy(update={"model": "changed-after-check"}))
        return snapshot

    monkeypatch.setattr(Preferences, "current", rotate)
    route, payload = cases["pdf"]
    response = client.post(
        route, json=dict(payload, allow_external=True), headers={HEADER: current}
    )
    assert response.status_code == 418
    assert seen == [("pdf", "current")]
    assert client.get("/api/preferences").json()["model"] == "changed-after-check"


def test_connection_revision_is_not_saved_with_the_run(tmp_path, monkeypatch):
    monkeypatch.setattr(Jobs, "_submit", lambda *args: None)
    with app_client(tmp_path) as client:
        revision = client.get("/api/preferences").raise_for_status().json()["revision"]
        response = client.post(
            "/api/runs",
            json={"mode": "live", "question": "Research", "allow_external": True},
            headers={HEADER: revision},
        )
        assert response.status_code == 202
        directory = tmp_path / "runs" / response.json()["run_id"]
        for name in ("request.json", "manifest.json"):
            assert revision not in (directory / name).read_text(encoding="utf-8")


def test_connection_guard_is_independent_of_offline_and_local_revisions(desk):
    client, cases, previous, current, seen = desk
    stale = {HEADER: previous}
    offline = client.post("/api/runs", json={"mode": "offline", "question": "Test"}, headers=stale)
    assert offline.status_code == 418 and seen == [("start", "current")]
    paper = cases["pdf"][1]["library_ids"][0]
    search = client.post(
        "/api/library/search", json={"query": "passage", "paper_ids": [paper]}, headers=stale
    )
    assert search.status_code == 200 and search.json()["hits"]
    for name, header in (("download", "X-ResearchOS-Revision"), ("explain", "X-ResearchOS-PDF")):
        route, payload = cases[name]
        response = client.post(
            route,
            json=dict(payload, allow_external=True),
            headers={HEADER: current, header: "0" * 64},
        )
        assert response.status_code == 409 and STALE not in response.headers
    assert len(seen) == 1
