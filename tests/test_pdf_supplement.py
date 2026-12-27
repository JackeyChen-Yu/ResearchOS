"""Comparison gaps launch independent, version-bound runs through the real graph."""

import json

import pytest
from test_hybrid_search import Axes
from test_library import app_client, intercept
from test_pdf_research import model_contract, pdf
from test_phase5_api import start, wait_state

from researchos.contracts import DIMENSION_LABELS
from researchos.persistence.library import Library
from researchos.storage import write_json
from researchos.tools import embedding

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.fixture
def comparison(tmp_path, monkeypatch):
    store = Library(tmp_path / "data")
    first = store.put_pdf(pdf("Feedback experiment"), title="Alpha")
    other = store.put_pdf(pdf("OtherPaper feedback"), title="OtherPaper")
    monkeypatch.setattr(embedding, "local_encoder", lambda _: Axes())
    roles = []
    respond = model_contract(roles)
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
            library_ids=[first.id, other.id],
            allow_external=True,
            max_model_calls=4,
            report_language="en",
            retrieval="rrf",
            require_approval=True,
        )
        parent = wait_state(client, url, {"completed", "partial"})
        assert roles == ["planner", "critic", "writer", "verify"]
        assert not parent.get("parent_run_id")
        assert client.get(url + "/report").json()["comparison"]["papers"][0]["cells"] == {}
        payloads.clear()
        body = {"library_id": first.id, "field": "budget", "allow_external": True}
        yield client, url, body, store, tmp_path / "runs" / parent["run_id"], payloads


def test_supplement_keeps_parent_and_only_sends_target_paper(comparison):
    client, url, body, store, directory, payloads = comparison
    original = (directory / "report.json").read_bytes()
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
    assert request["library_ids"] == [selected] and request["retrieval"] == "rrf"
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
    assert (directory / "report.json").read_bytes() == original
    assert len(client.get("/api/runs").json()) == 2


def test_supplement_denies_changed_scope_or_missing_dependencies_before_queue(
    comparison, monkeypatch
):
    client, url, body, store, _, payloads = comparison
    route = url + "/supplement"
    for override, code in (
        ({"allow_external": False}, 400),
        ({"allow_external": "true"}, 422),
        ({"library_id": "f" * 32}, 422),
        ({"field": "unknown"}, 422),
        ({"question": "override"}, 422),
        ({"max_model_calls": 20}, 422),
    ):
        assert client.post(route, json={**body, **override}).status_code == code
    with monkeypatch.context() as missing:

        def unavailable(_root):
            raise embedding.EmbeddingError("缺少 E5")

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
