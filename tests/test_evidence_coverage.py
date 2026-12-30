"""Archive/API contracts for local PDF evidence paths. No external model or download."""

import json
import sqlite3
from contextlib import closing
from hashlib import sha256

import pytest
from test_library import ROOT, app_client, intercept
from test_pdf_research import model_contract, pdf
from test_phase5_api import start, wait_state

from researchos.persistence.library import Library
from researchos.persistence.run import exclusive_run

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


@pytest.fixture
def archived(tmp_path, monkeypatch):
    library = Library(tmp_path / "data")
    first = library.put_pdf(pdf("Do not send entire paper", "Alpha feedback"), title="Alpha")
    second = library.put_pdf(pdf("Beta feedback"), title="Beta")
    library.put_pdf(pdf("PRIVATE feedback"), title="Unselected")
    roles = []
    with app_client(tmp_path) as client:
        client.patch(f"{ROOT}/{first.id}", json={"notes": "PRIVATE notes"})
        intercept(monkeypatch, model_contract(roles, assign_facts=True))
        url = start(
            client,
            mode="live",
            allow_external=True,
            library_ids=[first.id, second.id],
            max_model_calls=4,
        )
        view = wait_state(client, url, {"completed"})
        assert len(roles) == 4
        report = client.get(url + "/report")
        stamp = sha256(report.content).hexdigest()
        assert report.headers["X-ResearchOS-Report-Digest"] == stamp
        directory = tmp_path / "runs" / view["run_id"]
        yield client, url, report.json(), stamp, directory, library
        assert len(roles) == 4


def test_exact_originals_only_and_no_model_call_after_replacement(archived):
    client, url, report, stamp, _, library = archived
    path = url + "/evidence-coverage"
    assert client.get(path).status_code == 422
    assert client.get(path, params={"report_sha256": "0" * 64}).status_code == 409
    response = client.get(path, params={"report_sha256": stamp})
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    items = response.json()
    assert items["report_sha256"] == stamp
    assert "PRIVATE" not in response.text and "Do not send" not in response.text
    assert [p["title"] for p in items["papers"]] == ["Alpha", "Beta"]
    refs = {ref["number"]: ref for ref in report["references"]}
    for paper in items["papers"]:
        (row,) = paper["hits"]
        ref = refs[row["citation"]]
        assert row["rounds"] == [1] and row["selected"]
        assert row["evidence_id"] == ref["evidence"]["evidence_id"]
        assert row["excerpt"] == ref["evidence"]["exact_span"]
        assert row["page"] == ref["evidence"]["locator"]["page"]
        assert row["end"] - row["start"] == len(row["excerpt"])
        assert paper["sha256"] == ref["source"]["content_hash"]
        assert paper["paper_id"] == ref["source"]["library_id"]
    key = items["papers"][0]["paper_id"]
    library.remove_pdf(key)
    library.put_pdf(pdf("PRIVATE replacement"), paper_id=key)
    assert client.get(path, params={"report_sha256": stamp}).json() == items


def test_coverage_rejects_detached_order_selection_or_citations(archived):
    client, url, _, stamp, directory, _ = archived
    path = directory / "retrieval.json"
    raw = path.read_bytes()
    endpoint = url + "/evidence-coverage?report_sha256=" + stamp
    for field in ("drafts", "published_ids", "searches", "complete_ranking"):
        trace = json.loads(raw)
        trace[field] = False if field == "complete_ranking" else []
        path.write_text(json.dumps(trace), "utf8")
        fail = client.get(endpoint)
        assert fail.status_code == 409 and "feedback" not in fail.text
    path.write_bytes(raw)
    with exclusive_run(directory):
        assert client.get(endpoint).status_code == 409
    assert client.get(endpoint).status_code == 200
    path.unlink()
    assert client.get(endpoint).status_code == 409
    assert client.get(url + "/report").status_code == 200


def test_tampered_execution_event_cannot_change_evidence_panel(archived):
    client, url, _, stamp, directory, _ = archived
    with closing(sqlite3.connect(directory / "run.sqlite3")) as db, db:
        key, event = next(
            (key, json.loads(raw))
            for key, raw in db.execute("SELECT id,value FROM events")
            if json.loads(raw)["event_type"] == "worker_merged"
        )
        event["details"]["evidence_ids"] = []
        db.execute("UPDATE events SET value=? WHERE id=?", (json.dumps(event), key))
    response = client.get(url + "/evidence-coverage", params={"report_sha256": stamp})
    assert response.status_code == 409
    assert str(directory) not in response.text


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM operations WHERE category='local'",
        "UPDATE operations SET status='unknown' WHERE category='local'",
        "UPDATE operations SET key='detached' WHERE category='local'",
    ],
)
def test_coverage_needs_completed_matching_local_operations(archived, sql):
    client, url, _, stamp, directory, _ = archived
    with closing(sqlite3.connect(directory / "run.sqlite3")) as db, db:
        assert db.execute(sql).rowcount == 1
    assert (
        client.get(url + "/evidence-coverage", params={"report_sha256": stamp}).status_code == 409
    )
