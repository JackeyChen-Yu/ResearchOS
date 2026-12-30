"""Live-shaped synthetic PDF archives, in-process HTTP and no external transport."""

import sqlite3
from contextlib import closing
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient
from test_adaptive_study import read_request
from test_library import app_client, intercept
from test_pdf_research import model_contract, pdf
from test_phase2_live import output
from test_phase5_api import start, wait_state
from test_table_attribution import CLAIM, PAGE

from researchos.api import views
from researchos.api.app import DESKTOP_HEADER, create_app
from researchos.api.jobs import Jobs
from researchos.config import Settings
from researchos.persistence.artifacts import body
from researchos.persistence.library import Library

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
HEADER = "X-ResearchOS-Report-Digest"


@pytest.fixture
def archived(tmp_path, monkeypatch):
    library = Library(tmp_path / "data")
    paper = library.put_pdf(pdf("feedback\n" + PAGE, "feedback on prose"), title="Fixture")
    roles = []
    ordinary = model_contract(roles)

    def response(request):
        role, data = read_request(request)
        if role != "writer":
            return ordinary(request)
        roles.append(role)
        keys = {row["page"]: row["evidence_id"] for row in data["evidence"]}
        return output(
            {
                "summary_claims": [
                    {"claim_id": name, "kind": "fact", "text": text, "evidence_ids": [keys[page]]}
                    for page, name, text in (
                        (1, "first", CLAIM),
                        (1, "second", CLAIM.replace("9", "11")),
                        (2, "other", "The second page discusses feedback."),
                    )
                ]
            }
        )

    with app_client(tmp_path) as client:
        intercept(monkeypatch, response)
        url = start(
            client, mode="live", allow_external=True, library_ids=[paper.id], max_model_calls=4
        )
        view = wait_state(client, url, {"completed"})
        assert len(roles) == 4
        report = client.get(url + "/report").raise_for_status()
        stamp = sha256(report.content).hexdigest()
        assert report.headers[HEADER] == stamp
        refs = report.json()["references"]
        paths = {
            ref["evidence"]["locator"]["page"]: url + "/evidence/" + ref["evidence"]["evidence_id"]
            for ref in refs
        }
        directory = tmp_path / "runs" / view["run_id"]
        yield client, url, paths, stamp, directory
        assert len(roles) == 4


def test_only_bound_card_gets_a_claim_warning_and_no_archive_is_rewritten(archived):
    client, url, paths, stamp, directory = archived
    held = {file: file.read_bytes() for file in directory.glob("*.json*")}
    plain = client.get(paths[1]).raise_for_status().json()
    assert plain["verified"] and "table_warnings" not in plain
    result = client.get(paths[1], headers={HEADER: stamp})
    assert result.headers["Cache-Control"] == "no-store"
    card = result.json()
    warnings = card.pop("table_warnings")
    assert card == plain
    assert warnings["report_sha256"] == stamp
    (item,) = warnings["items"]
    assert item["claim_id"] == "first"
    assert all(word in item["message"] for word in ("归属待核对", "表 9", "第 1 页", "表 11"))
    assert "table_warnings" not in client.get(paths[2], headers={HEADER: stamp}).json()
    assert client.get(paths[1], headers={HEADER: "0" * 64}).json() == plain
    assert client.get(url + "/report").headers[HEADER] == stamp
    assert all(file.read_bytes() == raw for file, raw in held.items())


def test_no_bound_report_or_invalid_stamp_never_launches_an_archive_check(archived, monkeypatch):
    client, url, paths, stamp, _ = archived

    def fail(*args, **kwargs):
        pytest.fail("unbound request should not check the report")

    monkeypatch.setattr(views, "_checked_report", fail)
    for headers in ({}, {HEADER: "bad"}):
        for context in (False, True):
            card = client.get(paths[1], params={"context": context}, headers=headers).json()
            assert card["verified"] and "table_warnings" not in card
    with monkeypatch.context() as patch:
        patch.setattr(Jobs, "active", lambda self, name: True)
        assert client.get(url + "/report").status_code == 409
        card = client.get(paths[1], headers={HEADER: stamp}).json()
        assert card["verified"] and "table_warnings" not in card


def test_change_of_report_digest_and_tampered_claim_never_cross_bind(archived):
    client, url, paths, stamp, directory = archived
    path = directory / "report.json"
    report = client.get(url + "/report").json()
    report["title"] += " (new edition)"
    path.write_text(body(report), "utf-8")
    updated = client.get(url + "/report").raise_for_status()
    current = updated.headers[HEADER]
    assert current != stamp
    assert "table_warnings" not in client.get(paths[1], headers={HEADER: stamp}).json()
    assert client.get(paths[1], headers={HEADER: current}).json()["table_warnings"]
    report["summary_claims"][0]["text"] = CLAIM.replace("9", "8")
    forged = body(report).encode()
    path.write_bytes(forged)
    assert client.get(url + "/report").status_code == 409
    card = client.get(paths[1], headers={HEADER: sha256(forged).hexdigest()}).json()
    assert card["verified"] and "table_warnings" not in card


def test_old_archives_without_claim_receipts_and_missing_scope_remain_readable(archived):
    client, url, paths, stamp, directory = archived
    plain = client.get(paths[1]).json()
    path = directory / "request.json"
    original = path.read_bytes()
    path.write_text("{}", "utf-8")
    assert client.get(paths[1], headers={HEADER: stamp}).json() == plain
    path.write_bytes(original)
    (directory / "events.jsonl").write_bytes(b"")
    assert client.get(paths[1], headers={HEADER: stamp}).json() == plain
    with closing(sqlite3.connect(directory / "run.sqlite3")) as db, db:
        db.execute("DELETE FROM events")
    assert client.get(url + "/report").raise_for_status().headers[HEADER] == stamp
    assert client.get(paths[1], headers={HEADER: stamp}).json() == plain
    (directory / "report.json").unlink()
    assert client.get(paths[1], headers={HEADER: stamp}).json() == plain


def test_desktop_same_origin_card_accepts_digest_but_does_not_grant_access(archived, tmp_path):
    _, _, paths, stamp, _ = archived
    dist = tmp_path / "frontend"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<title>Fixture</title>", "utf-8")
    config = Settings(_env_file=None, researchos_data_dir=tmp_path / "data")
    app = create_app(config, tmp_path / "runs", dist, desktop_token="test-local")
    origin = "http://127.0.0.1:39210"
    with TestClient(app, base_url=origin) as desktop:
        assert desktop.get(paths[1], headers={HEADER: stamp}).status_code == 403
        desktop.get("/", headers={DESKTOP_HEADER: "test-local"}).raise_for_status()
        headers = {HEADER: stamp, "Origin": origin}
        assert desktop.get(paths[1], headers=headers).json()["table_warnings"]
        headers["Origin"] = "http://127.0.0.1:39211"
        assert desktop.get(paths[1], headers=headers).status_code == 403
