"""Local history projections from temporary request and manifest metadata."""

import json
import os
import stat
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from researchos.api import views
from researchos.api.app import create_app
from researchos.api.jobs import Jobs
from researchos.config import Settings
from researchos.persistence.run import exclusive_run
from researchos.storage import write_json

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)
URL = "/api/runs"


@pytest.fixture
def client(tmp_path):
    settings = Settings(_env_file=None, researchos_data_dir=tmp_path / "data")
    with TestClient(create_app(settings, tmp_path / "history"), base_url="http://127.0.0.1") as api:
        yield api


def archive(tmp_path, n, *, mode="live", count=0, question="Agent", status="completed", **metadata):
    folder = tmp_path / "history" / str(UUID(int=n))
    folder.mkdir(parents=True)
    request = {"question": question}
    if mode:
        request["mode"] = mode
    if count:
        request["library_ids"] = [f"{i + 1:032x}" for i in range(count)]
    write_json(folder / "request.json", request)
    write_json(folder / "manifest.json", {"status": status, **metadata})
    stamp = 1_700_000_000 + n
    os.utime(folder, (stamp, stamp))
    return folder


def rows(client, **params):
    response = client.get(URL, params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_search_uses_all_normalized_terms_across_question_and_model(client, tmp_path):
    one = archive(tmp_path, 1, question="ＡＧＥＮＴ  测试 Straße", model="DeepSeek-Ｖ４")
    archive(tmp_path, 2, question="Agent 测试 Straße", model="deepseek-v3")
    archive(tmp_path, 3, question="Agent 测试", model="deepseek-v4")
    (row,) = rows(client, q=" ＳＴＲＡＳＳＥ\n测试\t agent　v4  ")
    assert row["run_id"] == one.name
    assert row["question"] == "ＡＧＥＮＴ  测试 Straße" and row["model"] == "DeepSeek-Ｖ４"
    assert len(rows(client, q="  \n\t")) == 3
    assert len(rows(client, q="deepseek Ｖ４")) == 2
    assert not rows(client, q="测试 missing")


def test_history_uses_the_original_selection_without_reading_library_or_report(
    client, tmp_path, monkeypatch
):
    for count in (1, 2, 3):
        folder = archive(tmp_path, count, count=count)
        if count == 1:
            request = json.loads((folder / "request.json").read_bytes())
            write_json(folder / "request.json", {**request, "parent_run_id": str(UUID(int=5))})
        (folder / "report.json").write_bytes(b"not needed by the list")
    archive(tmp_path, 4, mode="offline", retrieval="frozen_fixture")
    archive(tmp_path, 5, mode="papers")
    archive(tmp_path, 6, mode="live", retrieval="online_papers")
    archive(tmp_path, 7, mode=None)
    archive(tmp_path, 8, retrieval="frozen_published_papers")
    orphan = archive(tmp_path, 9, retrieval="library_pdf")
    (orphan / "request.json").unlink()
    original = os.open

    def metadata_only(path, *args, **kwargs):
        assert Path(path).name in ("request.json", "manifest.json")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", metadata_only)
    library = rows(client, source="library")
    assert sorted(r["library_count"] for r in library) == [1, 2, 3]
    assert all(r["source"] == "library" and r["report_ready"] for r in library)
    assert {r["mode"] for r in rows(client, source="online")} == {"live", "papers"}
    assert [r["mode"] for r in rows(client, source="offline")] == ["offline"]
    unknown = [r for r in rows(client) if r["source"] is None]
    assert {r["run_id"] for r in unknown} == {str(UUID(int=i)) for i in (7, 8, 9)}
    assert not (tmp_path / "data" / "library.sqlite3").exists()


def test_combined_filters_precede_limit_and_offset_with_a_31st_row(client, tmp_path):
    expected = []
    for n in range(1, 101):
        if n % 3 == 0:
            expected.append(archive(tmp_path, n, status="partial", count=1, model="V1").name)
        elif n % 3 == 1:
            archive(tmp_path, n, count=1, status="partial", model="V2")
        else:
            archive(
                tmp_path, n, count=n % 2, status="completed" if n % 2 else "partial", model="V1"
            )
    expected.reverse()
    filters = {"source": "library", "status": "partial", "q": "V1 agent"}
    assert len(rows(client)) == 20
    first = rows(client, **filters, limit=31)
    assert [r["run_id"] for r in first] == expected[:31]
    tail = rows(client, **filters, limit=31, offset=30)
    assert [r["run_id"] for r in tail] == expected[30:]
    assert not rows(client, **filters, offset=len(expected))
    assert not rows(client, offset=10**25)


def test_status_misses_skip_requests_and_a_full_page_stops_reading(client, tmp_path, monkeypatch):
    for n in range(1, 81):
        archive(tmp_path, n)
    reads = Counter()
    original = views._history_record

    def tracked(path, parent):
        reads[path.name] += 1
        return original(path, parent)

    monkeypatch.setattr(views, "_history_record", tracked)
    assert not rows(client, status="failed")
    assert reads == {"manifest.json": 80}
    reads.clear()
    assert len(rows(client, status="completed", limit=31)) == 31
    assert reads == {"manifest.json": 31, "request.json": 31}


@pytest.mark.parametrize("replacement", ["larger", "other_handle", "linked", "symlink"])
def test_replaced_and_multiply_linked_files_are_not_read(
    client, tmp_path, monkeypatch, replacement
):
    archive(tmp_path, 1)
    target = archive(tmp_path, 2) / "request.json"
    unrelated = tmp_path / "unrelated.json"
    unrelated.write_bytes(target.read_bytes().replace(b"Agent", b"OTHER"))
    original_stat, original_open = Path.lstat, os.open

    def linked(path):
        info = original_stat(path)
        if path == target and replacement in ("linked", "symlink"):
            # No symlink privilege or filesystem hard-link support required on CI.
            if replacement == "linked":
                return SimpleNamespace(st_mode=info.st_mode, st_nlink=2, st_size=info.st_size)
            return SimpleNamespace(st_mode=stat.S_IFLNK)
        return info

    def swap(path, *args, **kwargs):
        if path == target:
            assert replacement not in ("linked", "symlink")
            if replacement == "larger":
                target.write_bytes(b" " * 400_000 + unrelated.read_bytes())
            else:
                path = unrelated
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "lstat", linked)
    monkeypatch.setattr(os, "open", swap)
    (item,) = rows(client)
    assert item["run_id"] == str(UUID(int=1))


def test_invalid_json_schema_or_conflicting_identity_cannot_replace_a_header(client, tmp_path):
    good = archive(tmp_path, 1)
    archive(tmp_path, 2, run_id=good.name)
    (archive(tmp_path, 3) / "request.json").write_bytes(b"null")
    (archive(tmp_path, 4) / "manifest.json").write_bytes(
        b'{"status":"failed","status":"completed"}'
    )
    (archive(tmp_path, 5) / "request.json").write_bytes(b'{"question":"private","question":"x"}')
    assert [row["run_id"] for row in rows(client)] == [good.name]


def test_history_respects_a_separate_worker_without_creating_stale_lock_files(client, tmp_path):
    folder = archive(tmp_path, 1, status="running")
    before = set(folder.iterdir())
    assert rows(client)[0]["status"] == "incomplete"
    assert set(folder.iterdir()) == before
    with exclusive_run(folder):
        assert rows(client)[0]["status"] == "running"
    assert rows(client)[0]["status"] == "incomplete"
    if os.name == "posix":
        lock = folder / ".run.lock"
        lock.unlink()
        outside = tmp_path / "unrelated"
        lock.symlink_to(outside)
        assert rows(client) == [] and not outside.exists()


def test_non_text_model_and_invalid_utf8_scalar_cannot_break_json(client, tmp_path):
    for n, model in enumerate([{"PRIVATE": "hidden"}, "https://PRIVATE", "ignored"], start=1):
        folder = archive(tmp_path, n, model=model)
    (folder / "manifest.json").write_bytes(b'{"status":"completed","model":"\\ud800"}')
    assert [r["model"] for r in rows(client)] == [None, None, None]


def test_status_uses_effective_worker_state_and_rejects_invalid_filters(
    client, tmp_path, monkeypatch
):
    states = (
        "queued",
        "running",
        "completed",
        "partial",
        "insufficient_evidence",
        "awaiting_approval",
        "failed",
        "incomplete",
    )
    folders = [archive(tmp_path, i, status=status) for i, status in enumerate(states, 1)]
    active = {f.name for f in folders[:2]}
    monkeypatch.setattr(Jobs, "active", lambda self, run_id: run_id in active)
    for state, folder in zip(states, folders, strict=True):
        assert [r["run_id"] for r in rows(client, status=state)] == [folder.name]
    active.clear()
    active.add(folders[2].name)
    assert len(rows(client, status="incomplete")) == 3
    assert [r["run_id"] for r in rows(client, status="running")] == [folders[2].name]
    for params in ({"status": "done"}, {"source": "live"}, {"limit": 101}, {"offset": -1}):
        assert client.get(URL, params=params).status_code == 422


def test_broken_or_disappearing_headers_do_not_leak_or_hide_healthy_history(
    client, tmp_path, monkeypatch
):
    kept = archive(
        tmp_path,
        1,
        question=r"Question C:\Users\PRIVATE\paper.pdf",
        model="Bearer PRIVATEtoken",
        finished_at="/Users/PRIVATE",
        api_key="PRIVATE",
        report="PRIVATE",
        paths=["PRIVATE"],
        internal={"setting": "PRIVATE"},
    )
    for i, (name, body) in enumerate(
        [
            ("manifest.json", b"[]"),
            ("request.json", b"{"),
            ("request.json", b"\xff"),
            ("request.json", b" " * 300_000),
            ("manifest.json", b"[" * 10000),
        ],
        2,
    ):
        (archive(tmp_path, i) / name).write_bytes(body)
    moved = archive(tmp_path, 9)
    before_stat = archive(tmp_path, 10)
    original_stat = Path.lstat
    original_read = views._history_record

    def lstat(path):
        if path == before_stat:
            raise FileNotFoundError("PRIVATE")
        return original_stat(path)

    def read(path, parent):
        if path.parent == moved and path.name == "request.json":
            moved.rename(moved.with_name(".removed"))
        return original_read(path, parent)

    monkeypatch.setattr(Path, "lstat", lstat)
    monkeypatch.setattr(views, "_history_record", read)
    (item,) = rows(client)
    assert item["run_id"] == kept.name and "PRIVATE" not in json.dumps(item)
    assert not rows(client, q="PRIVATE")
    assert set(item) == {
        "run_id",
        "status",
        "mode",
        "question",
        "report_ready",
        "finished_at",
        "model",
        "source",
        "library_count",
    }
