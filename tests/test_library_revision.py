"""Concurrency and version-bound UI actions, using only disposable local documents."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier
from uuid import uuid4

import pytest
from test_library import HEADERS, PDF, ROOT, app_client

from researchos.persistence.library import Library, LibraryConflict, LibraryPaper, PaperEdit

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def version(paper):
    return {"X-ResearchOS-Revision": paper["revision"]}


def test_editor_revision_is_derived_and_ignores_scrolling(tmp_path):
    with app_client(tmp_path) as client:
        first = client.post(f"{ROOT}/import?title=Base", content=PDF, headers=HEADERS).json()
        url = f"{ROOT}/{first['id']}"
        assert client.get(url).json() == first
        assert len(first["revision"]) == 64
        after_scroll = client.patch(
            url, json={"page": 3}, headers={"X-ResearchOS-PDF": first["pdf_sha256"]}
        ).json()
        assert after_scroll["revision"] == first["revision"]
        saved = client.patch(url, json={"notes": "My draft"}, headers=version(first)).json()
        assert saved["page"] == 3 and saved["revision"] != first["revision"]
        assert (
            client.patch(
                url, json={"page": 4}, headers={"X-ResearchOS-PDF": first["pdf_sha256"]}
            ).json()["notes"]
            == "My draft"
        )
        assert client.patch(url, json={"notes": "stale"}, headers=version(first)).status_code == 409
        assert client.delete(url + "/pdf", headers=version(first)).status_code == 409
        assert client.delete(url, headers=version(first)).status_code == 409
        assert (
            client.patch(
                url, json={"title": "oops"}, headers={"X-ResearchOS-Revision": "bad"}
            ).status_code
            == 422
        )
        latest = client.get(url).json()
        assert latest["page"] == 4 and latest["notes"] == "My draft" and latest["has_pdf"]
        assert latest["revision"] == saved["revision"]
    with closing(sqlite3.connect(tmp_path / "data/library.sqlite3")) as db:
        raw = json.loads(db.execute("SELECT metadata FROM papers").fetchone()[0])
        assert not {"revision", "pdf_sha256", "has_pdf"}.intersection(raw)
    with app_client(tmp_path) as client:
        assert client.get(url).json() == latest
        assert client.delete(url, headers=version(latest)).status_code == 204
        assert client.get(url).status_code == 404


def test_replaced_pdf_rejects_old_progress_export_and_model_context(tmp_path, monkeypatch):
    import researchos.api.library as api_library

    monkeypatch.setattr(api_library, "explain_selection", lambda *a: pytest.fail("model called"))
    monkeypatch.setattr(api_library, "download_pdf", lambda *a, **k: pytest.fail("network"))
    with app_client(tmp_path) as client:
        first = client.post(f"{ROOT}/import?title=first", headers=HEADERS, content=PDF).json()
        url = f"{ROOT}/{first['id']}"
        file = url + "/pdf"
        removed = client.delete(file, headers=version(first)).json()
        assert removed["revision"] != first["revision"]
        second = PDF.replace(b"1.7", b"1.6")
        assert (
            client.post(file, headers=HEADERS | version(first), content=second).status_code == 409
        )
        new = client.post(file, headers=HEADERS | version(removed), content=second).json()
        assert new["revision"] not in [first["revision"], removed["revision"]]
        old = {"X-ResearchOS-PDF": first["pdf_sha256"]}
        assert client.patch(url, json={"page": 9}, headers=old).status_code == 409
        assert (
            client.get(file, params={"download": True, "sha256": first["pdf_sha256"]}).status_code
            == 409
        )
        data = {"question": "What?", "page": 1, "text": "old", "allow_external": True}
        assert client.post(url + "/explain", json=data, headers=old).status_code == 409
        assert (
            client.post(
                url + "/download", json={"allow_external": True}, headers=version(removed)
            ).status_code
            == 409
        )
        assert client.delete(file, headers=version(first)).status_code == 409
        assert client.get(url).json() == new


def test_revision_check_and_update_use_one_write_transaction(tmp_path):
    db = Library(tmp_path)
    original = db.add(LibraryPaper(title="Base"))
    entered = Barrier(2)

    def edit(text):
        entered.wait(timeout=10)
        try:
            return db.edit(original.id, PaperEdit(notes=text), revision=original.revision).notes
        except LibraryConflict:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        values = list(executor.map(edit, ("first", "second")))
    assert values.count(None) == 1
    assert db.get(original.id).notes in values


def test_legacy_evidence_missing_sources_never_returns_local_path(tmp_path):
    location = tmp_path / "runs" / str(uuid4())
    location.mkdir(parents=True)
    (location / "evidence.jsonl").write_text("")
    with app_client(tmp_path) as client:
        response = client.get(f"/api/runs/{location.name}/evidence/example")
    assert response.status_code == 404
    assert response.json()["detail"] == "证据来源文件缺失，请检查原始运行记录"
    assert str(tmp_path) not in response.text
