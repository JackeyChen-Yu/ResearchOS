"""Comparison gaps launch independent, version-bound runs through the real graph."""

import json
import sqlite3
from contextlib import closing

import pytest
from test_hybrid_search import Axes
from test_library import app_client, intercept
from test_pdf_research import model_contract, pdf
from test_phase5_api import start, wait_state

from researchos.contracts import DIMENSION_LABELS
from researchos.persistence.library import Library, LibraryPaper
from researchos.persistence.sqlite_paths import sqlite_path
from researchos.storage import write_json
from researchos.tools import embedding

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.fixture(params=["library", "study"])
def comparison(tmp_path, monkeypatch, request):
    store = Library(tmp_path / "data")
    alpha = store.add(LibraryPaper(title="Alpha", arxiv_id="2401.00001v1", doi="10.1234/alpha"))
    beta = store.add(LibraryPaper(title="OtherPaper", arxiv_id="2401.00002v1"))
    first = store.put_pdf(pdf("Feedback experiment"), paper_id=alpha.id)
    other = store.put_pdf(pdf("OtherPaper feedback"), paper_id=beta.id)
    selection = {"library_ids": [first.id, other.id], "retrieval": "rrf"}
    if request.param != "library":
        identifiers = [alpha.arxiv_id, beta.arxiv_id]
        if request.param == "partial":
            identifiers.append("2401.00003v1")
        elif request.param == "alias":
            identifiers.append(alpha.doi)
        selection = {"paper_study": {"identifiers": identifiers, "sources": []}}
    monkeypatch.setattr(embedding, "local_encoder", lambda _: Axes())
    roles = []
    respond = model_contract(roles, assign_facts=request.param == "study")
    payloads = []

    def capture(request):
        payloads.append(request.content)
        return respond(request)

    with app_client(tmp_path) as client:
        intercept(monkeypatch, capture)
        url = start(
            client,
            question="Compare feedback " + "x" * 3983,
            mode="live",
            allow_external=True,
            max_model_calls=4,
            report_language="en",
            require_approval=True,
            **selection,
        )
        parent = wait_state(client, url, {"completed", "partial"})
        assert roles == ["planner", "critic", "writer", "verify"]
        assert not parent.get("parent_run_id")
        report = client.get(url + "/report").json()
        cells = report["comparison"]["papers"][0]["cells"]
        assert set(cells) == ({"method"} if request.param == "study" else set())
        if request.param == "partial":
            assert (
                parent["status"] == "partial" and report["study_papers"][-1]["status"] == "missing"
            )
        if request.param == "alias":
            assert report["study_papers"][-1]["status"] == "duplicate"
        payloads.clear()
        body = {"library_id": first.id, "field": "budget", "allow_external": True}
        yield client, url, body, store, tmp_path / "runs" / parent["run_id"], payloads


@pytest.mark.parametrize("comparison", ["library", "study", "partial", "alias"], indirect=True)
def test_supplement_keeps_parent_and_only_sends_target_paper(comparison):
    client, url, body, store, directory, payloads = comparison
    original = {
        name: (directory / name).read_bytes()
        for name in ("request.json", "manifest.json", "report.json", "run.sqlite3")
    }
    parent = json.loads(original["request.json"])
    if parent.get("paper_study"):
        assert parent["library_ids"] is None
    selected = body["library_id"]
    for paper in store.papers():
        if paper.id != selected:
            store.remove_pdf(paper.id)
    client.patch(
        f"/api/library/{selected}", json={"title": "PRIVATE rename", "notes": "PRIVATE notes"}
    ).raise_for_status()
    headers = {"X-ResearchOS-Submission": "a" * 32}
    response = client.post(url + "/supplement", json=body, headers=headers)
    assert response.status_code == 202 and response.json()["status"] == "queued"
    child = response.json()["run_id"]
    assert client.get("/api/submission", headers=headers).json()["run_id"] == child
    assert client.post(url + "/supplement", json=body, headers=headers).status_code == 409
    assert (
        client.post("/api/runs", json={"question": "duplicate"}, headers=headers).status_code == 409
    )
    assert child != directory.name
    child_url = f"/api/runs/{child}"
    done = wait_state(client, child_url, {"completed"})
    assert done["parent_run_id"] == directory.name
    assert done["tools"] == ["search_local"]
    assert done["usage"]["external_tool_calls"] == 0
    assert done["usage"]["model_calls"] == len(payloads) == 4
    assert all(b"OtherPaper" not in payload for payload in payloads)
    assert all(b"Alpha" in payload and b"PRIVATE" not in payload for payload in payloads)
    request = json.loads((directory.parent / child / "request.json").read_bytes())
    assert request["library_ids"] == [selected] and request["retrieval"] == parent["retrieval"]
    assert not request.get("paper_study")
    assert request["report_language"] == "en" and request["require_approval"]
    assert request["max_model_calls"] == 4 and request["max_tools"] == 2
    assert request["max_rounds"] == 1 and len(request["question"]) == 4000
    assert DIMENSION_LABELS["budget"] in request["question"]
    assert "Compare feedback" in request["question"] and request["question"].endswith("…")
    report = client.get(child_url + "/report").json()
    (ref,) = report["references"]
    assert report["library_titles"] == ["Alpha"] and ref["source"]["title"] == "Alpha"
    assert store.get(selected).title == "PRIVATE rename"
    assert ref["source"]["library_id"] == selected and ref["evidence"]["locator"]["page"] == 1
    assert all((directory / name).read_bytes() == data for name, data in original.items())
    assert len(client.get("/api/runs").json()) == 2


def test_supplement_denies_changed_scope_or_missing_dependencies_before_queue(
    comparison, monkeypatch
):
    client, url, body, store, directory, payloads = comparison
    route = url + "/supplement"
    assert (
        client.post(
            route, json={k: v for k, v in body.items() if k != "allow_external"}
        ).status_code
        == 400
    )
    assert (
        client.post(route, json=body, headers={"Origin": "https://invalid.example"}).status_code
        == 403
    )
    stale = {"X-ResearchOS-Connection": "0" * 32}
    assert client.post(route, json=body, headers=stale).status_code == 409
    for override, code in (
        ({"allow_external": False}, 400),
        ({"allow_external": "true"}, 422),
        ({"library_id": "f" * 32}, 422),
        ({"field": "unknown"}, 422),
        ({"question": "override"}, 422),
        ({"max_model_calls": 20}, 422),
        ({"paper_study": {}}, 422),
        ({"pdf_versions": {}}, 422),
        ({"require_approval": False}, 422),
    ):
        assert client.post(route, json={**body, **override}).status_code == code
    if json.loads((directory / "request.json").read_bytes())["retrieval"] == "rrf":

        def unavailable(_root):
            raise embedding.EmbeddingError("缺少 E5")

        with monkeypatch.context() as missing:
            missing.setattr(embedding, "local_encoder", unavailable)
            assert client.post(route, json=body).status_code == 422
    store.remove_pdf(body["library_id"])
    assert client.post(route, json=body).status_code == 404
    # Detect replacement before attempting to parse an image-only PDF.
    store.put_pdf(pdf(""), paper_id=body["library_id"])
    assert client.post(route, json=body).status_code == 409
    assert not payloads and len(client.get("/api/runs").json()) == 1


def test_supplement_rejects_invalid_history_and_existing_evidence(comparison):
    client, url, body, _, directory, payloads = comparison
    path = directory / "report.json"
    manifest = directory / "manifest.json"
    saved = json.loads(manifest.read_bytes())
    route = url + "/supplement"
    write_json(manifest, {**saved, "status": "awaiting_approval"})
    assert client.post(route, json=body).status_code == 409
    write_json(manifest, saved)
    original = path.read_bytes()
    for change in ("filled", "paper", "version", "legacy"):
        report = json.loads(original)
        row = next(
            p for p in report["comparison"]["papers"] if p["library_id"] == body["library_id"]
        )
        if change == "filled":
            row["cells"][body["field"]] = report["summary_claims"][0]
        elif change == "paper":
            row["library_id"] = "0" * 32
        elif change == "version":
            row["sha256"] = "0" * 64
        else:
            del report["comparison"]
        write_json(path, report)
        assert client.post(route, json=body).status_code == 409
        if change == "filled":
            assert client.get(url + "/report").status_code == 409
    assert client.get(url + "/report").status_code == 200
    path.unlink()
    assert client.post(route, json=body).status_code == 409
    assert not payloads and len(client.get("/api/runs").json()) == 1


@pytest.mark.parametrize("comparison", ["study"], indirect=True)
def test_supplement_needs_the_original_study_and_its_resolved_snapshot(comparison):
    client, url, body, _, directory, payloads = comparison
    route = url + "/supplement"
    filled = client.post(route, json={**body, "field": "method"})
    assert filled.status_code == 409 and "已有依据" in filled.json()["detail"]
    request_file = directory / "request.json"
    report_file = directory / "report.json"
    request = json.loads(request_file.read_bytes())
    report = json.loads(report_file.read_bytes())
    ids = [row["library_id"] for row in report["study_papers"]]
    for edit in (
        {"library_ids": ids},
        {"paper_study": None, "library_ids": ids},
        {"require_approval": False},
        {"report_language": "zh"},
    ):
        write_json(request_file, {**request, **edit})
        assert client.post(route, json=body).status_code == 409
    write_json(request_file, request)

    database = directory / "run.sqlite3"
    with closing(sqlite3.connect(sqlite_path(database))) as db:
        state = dict(
            db.execute(
                "SELECT key,value FROM state WHERE key IN "
                "('request','study_papers','pdf_versions','pdf_titles')"
            )
        )
        saved = json.loads(state["request"])

        def replace(key, value):
            with db:
                db.execute("INSERT OR REPLACE INTO state(key,value) VALUES (?,?)", (key, value))

        for key, value in state.items():
            with db:
                db.execute("DELETE FROM state WHERE key=?", (key,))
            assert client.post(route, json=body).status_code == 409
            replace(key, value)

        for key, value in (
            ("request", {**saved, "library_ids": ids[:1]}),
            ("request", {**saved, "question": "different study"}),
            ("pdf_versions", {**json.loads(state["pdf_versions"]), ids[1]: "0" * 64}),
            ("pdf_titles", {**json.loads(state["pdf_titles"]), ids[0]: "private rename"}),
            ("study_papers", []),
        ):
            replace(key, json.dumps(value))
            assert client.post(route, json=body).status_code == 409
            replace(key, state[key])

        # Matching forged report and resolution rows still cannot authorize a
        # different identifier, an unresolved source or an unselected PDF.
        alpha, beta = report["study_papers"]
        for change in (
            {"identifier": "arxiv:2401.00003v1"},
            {"status": "missing"},
            {"library_id": "f" * 32},
            {"sha256": "0" * 64},
        ):
            rows = [{**alpha, **change}, beta]
            write_json(report_file, {**report, "study_papers": rows})
            assert client.post(route, json=body).status_code == 409
            replace("study_papers", json.dumps(rows))
            assert client.post(route, json=body).status_code == 409
            replace("study_papers", state["study_papers"])
        write_json(report_file, report)
        replace("study_revision", "1")
        assert client.post(route, json=body).status_code == 409
    database.unlink()
    assert client.post(route, json=body).status_code == 409
    assert not payloads and len(client.get("/api/runs").json()) == 1
