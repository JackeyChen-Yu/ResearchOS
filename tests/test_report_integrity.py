"""Checked PDF attachments, stale archives and the stricter paid supplement boundary."""

import json
import sqlite3
from contextlib import closing

import pytest
from test_pdf_supplement import comparison as comparison

from researchos.api import app
from researchos.persistence.sqlite_paths import sqlite_path
from researchos.storage import write_json

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def test_pdf_download_renders_checked_content_without_reopening_the_file(comparison, monkeypatch):
    client, url, _, _, folder, outgoing = comparison
    route = url + "/report"
    expected = json.loads((folder / "report.json").read_bytes())
    original_md = (folder / "report.md").read_bytes()
    (folder / "report.md").write_bytes(b"stale markdown")
    response = client.get(route + "?format=md&download=true")
    assert response.status_code == 200 and response.content == original_md
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-researchos-citations"] == "checked"
    assert (folder / "report.md").read_bytes() == b"stale markdown"
    real = app.citation_export

    def swap(*args, **kwargs):
        checked = real(*args, **kwargs)
        # A late FileResponse would read the replacement instead of the verified payload.
        (folder / "report.json").write_bytes(b"{}")
        return checked

    monkeypatch.setattr(app, "citation_export", swap)
    attachment = client.get(route + "?format=json&download=true")
    assert attachment.status_code == 200 and attachment.json() == expected
    assert client.get(route).status_code == 409
    assert not outgoing


def test_pdf_tampering_and_partial_ledger_cannot_downgrade_to_unverified(comparison):
    client, url, body, _, folder, outgoing = comparison
    raw = (folder / "report.json").read_bytes()
    doc = json.loads(raw)
    item = doc["references"][0]["evidence"]
    item["exact_span"] = "?" * len(item["exact_span"])
    write_json(folder / "report.json", doc)
    for broken in ("span", "missing_snapshots"):
        if broken == "missing_snapshots":
            (folder / "report.json").write_bytes(raw)
            (folder / "snapshots.jsonl").unlink()
        for suffix in ("", "?format=md&download=true", "?format=json&download=true"):
            result = client.get(url + "/report" + suffix)
            assert result.status_code == 409 and "content-disposition" not in result.headers
            assert str(folder) not in result.text
        assert client.post(url + "/supplement", json=body).status_code == 409
        assert (
            client.post(
                url + "/conversation",
                json={"revision": "0", "allow_external": True, "question": "Scope?"},
            ).status_code
            == 409
        )
    assert not outgoing


def test_pdf_claim_must_match_verified_text_kind_and_order_at_every_entry(comparison):
    client, url, body, _, folder, outgoing = comparison
    stamp = client.get(url + "/report").headers["x-researchos-report-digest"]
    file = folder / "report.json"
    saved = file.read_bytes()
    original = json.loads(saved)["summary_claims"][0]
    assert len(original["evidence_ids"]) == 2
    for change in (
        {"text": "PRIVATE changed text"},
        {"kind": "proposal"},
        {"evidence_ids": list(reversed(original["evidence_ids"]))},
    ):
        doc = json.loads(saved)
        doc["summary_claims"][0].update(change)
        write_json(file, doc)
        for suffix in ("", "?format=md&download=true", "?format=json&download=true"):
            response = client.get(url + "/report" + suffix)
            assert response.status_code == 409 and "PRIVATE" not in response.text
            assert "x-researchos-report-digest" not in response.headers
        assert client.get(url + "/evidence-coverage?report_sha256=" + stamp).status_code == 409
        assert client.post(url + "/supplement", json=body).status_code == 409
        answer = client.post(
            url + "/conversation",
            json={"revision": "0", "question": "Scope?", "allow_external": True},
        )
        assert answer.status_code == 409 and "PRIVATE" not in answer.text
    # Either remaining record can still detect the mismatch on its own.
    exported = folder / "events.jsonl"
    log = exported.read_bytes()
    exported.unlink()
    assert client.get(url + "/report").status_code == 409
    exported.write_bytes(log)
    (folder / "run.sqlite3").unlink()
    assert client.get(url + "/report").status_code == 409
    assert not outgoing


def test_pdf_receipt_disagreement_is_distinct_from_legacy_without_digests(comparison):
    client, url, _, _, folder, outgoing = comparison
    file = folder / "events.jsonl"
    rows = [json.loads(line) for line in file.read_bytes().splitlines()]
    row = next(event for event in rows if event["event_type"] == "citations_checked")
    key = "cited_claims_sha256"
    assert row["details"].pop(key)
    file.write_bytes(b"")
    assert client.get(url + "/report").status_code == 409
    file.write_text("".join(json.dumps(event) + "\n" for event in rows), "utf8")
    assert client.get(url + "/report").status_code == 409
    with closing(sqlite3.connect(sqlite_path(folder / "run.sqlite3"))) as db:
        for invalid in (None, "", "0" * 64, "g" * 64):
            row["details"][key] = invalid
            file.write_text("".join(json.dumps(event) + "\n" for event in rows), "utf8")
            with db:
                db.execute(
                    "UPDATE events SET value=? WHERE id=?", (json.dumps(row), row["event_id"])
                )
            assert client.get(url + "/report").status_code == 409
        del row["details"][key]
        del row["duration_ms"]
        file.write_text("".join(json.dumps(event) + "\n" for event in rows), "utf8")
        with db:
            db.execute("UPDATE events SET value=? WHERE id=?", (json.dumps(row), row["event_id"]))
    response = client.get(url + "/report")
    assert response.status_code == 200
    assert response.headers["x-researchos-report-access"] == "interactive"
    assert not outgoing


def test_missing_run_ledger_allows_reading_but_never_authorizes_a_child(comparison):
    client, url, body, _, folder, outgoing = comparison
    assert client.get(url + "/report").headers["x-researchos-report-access"] == "interactive"
    (folder / "run.sqlite3").unlink()
    for suffix in ("", "?format=md&download=true", "?format=json&download=true"):
        result = client.get(url + "/report" + suffix)
        assert result.status_code == 200 and result.headers["x-researchos-citations"] == "checked"
    assert client.post(url + "/supplement", json=body).status_code == 409
    assert client.get(url + "/report").headers["x-researchos-report-access"] == "read-only"
    response = client.post(
        url + "/conversation",
        json={"revision": "0", "question": "Why?", "allow_external": True},
    )
    assert response.status_code == 409 and "仅供阅读" in response.text
    assert not (folder / "conversation.json").exists()
    assert not outgoing


def test_paid_supplement_needs_original_identity_and_active_scope_in_both_records(comparison):
    client, url, body, _, folder, outgoing = comparison
    file = folder / "request.json"
    old = json.loads(file.read_bytes())
    manifest = folder / "manifest.json"
    saved = json.loads(manifest.read_bytes())
    route = url + "/supplement"
    for key, replacement in (
        ("mode", "offline"),
        ("run_id", "unrelated"),
        ("thread_id", "other"),
        ("pdf_index_sha256", "0" * 64),
        ("stop_reason", "cancelled"),
        ("strategy", "B0"),
        ("retrieval", "online_papers"),
        ("tools", ["search_arxiv"]),
    ):
        write_json(manifest, saved | {key: replacement})
        assert client.post(route, json=body).status_code == 409
    write_json(manifest, saved)
    with closing(sqlite3.connect(sqlite_path(folder / "run.sqlite3"))) as db:
        state = dict(db.execute("SELECT key, value FROM state"))
        resolved = json.loads(state["request"])
        for key in ("user_id", "project_id", "require_approval"):
            for missing in (True, False):
                public, internal = old.copy(), resolved.copy()
                for record in (public, internal):
                    if missing:
                        del record[key]
                    elif key != "require_approval":
                        record[key] = "another"
                if key == "require_approval" and not missing:
                    continue
                write_json(file, public)
                with db:
                    db.execute(
                        "UPDATE state SET value=? WHERE key='request'", (json.dumps(internal),)
                    )
                assert client.post(route, json=body).status_code == 409
        write_json(file, old)
        with db:
            db.execute("UPDATE state SET value=? WHERE key='request'", (state["request"],))
        for key in ("pdf_versions", "pdf_titles", "retriever", "pdf_index_sha256", "ledger"):
            with db:
                db.execute("DELETE FROM state WHERE key=?", (key,))
            assert client.post(route, json=body).status_code == 409
            with db:
                db.execute("INSERT INTO state(key,value) VALUES(?,?)", (key, state[key]))
    assert not outgoing and len(client.get("/api/runs").json()) == 1
