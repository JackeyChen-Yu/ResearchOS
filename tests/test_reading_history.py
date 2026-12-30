"""Only checked, closed topic runs may supply earlier citations to a local draft."""

import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_research_update import limited_archive
from test_update_plan import make_run, read
from test_update_reading import hashes

from researchos.api import reading_history as history
from researchos.api.app import create_app
from researchos.config import Settings
from researchos.storage import write_json

pytestmark = pytest.mark.allow_hosts(["127.0.0.1"], allow_unix_socket=True)


def idle(_):
    return False


def manifest(path, **kw):
    write_json(path / "manifest.json", read(path / "manifest.json") | kw)


def current(root, *, empty=True):
    run = make_run(root, policy="topic-search-v3", version="v2")
    manifest(run, finished_at="2025-01-04T00:00:00Z")
    if empty:
        # Reuse a delivered empty export with the same question and report semantics.
        staging = root / "staging"
        staging.mkdir()
        sample = limited_archive(staging, 4, [("empty", None)])
        for file in sample.iterdir():
            if file.name not in ("request.json", "manifest.json"):
                (run / file.name).write_bytes(file.read_bytes())
        manifest(run, status="insufficient_evidence", stop_reason="model_budget")
    return run


def test_opt_in_history_uses_newest_finished_and_no_abstract_or_credentials(tmp_path):
    new = current(tmp_path)
    latest = make_run(tmp_path, policy="topic-search-v2", version="v4")
    manifest(latest, finished_at="2025-01-03T00:00:00+00:00")
    older = make_run(tmp_path, policy="topic-search-v1")
    manifest(older, finished_at="2025-01-03T01:00:00+08:00")
    make_run(tmp_path, question="Other topic")
    initial = hashes(tmp_path)
    endpoint = f"/api/runs/{new.name}/reading-history"
    with TestClient(
        create_app(Settings(_env_file=None), tmp_path), base_url="http://127.0.0.1"
    ) as api:
        response = api.get(endpoint)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert api.get(endpoint).json() == response.json()
        assert api.get(endpoint, headers={"Origin": "https://outside.invalid"}).status_code == 403
        assert api.post(endpoint).status_code == 405
    body = response.json()
    assert body["previous_policy"] == "topic-search-v2"
    assert body["current_policy"] == "topic-search-v3"
    assert body["run_id"] == new.name and not body["limited"]
    assert len(body["fingerprint"]) == 64
    context = json.dumps([new.name, "Synthetic research", []], separators=(",", ":"))
    assert body["context"] == sha256(context.encode()).hexdigest()
    assert "撤稿" in body["warnings"][0]
    (candidate,) = body["suggestions"]
    assert candidate["identifier"] == "arxiv:9912.99991v4"
    assert candidate["cited"] and not candidate["pinned"]
    assert "1 条事实或推论" in candidate["reason"] and body["unbound"] == 1
    assert all(
        private not in response.text
        for private in (
            "Same title",
            "Synthetic research",
            "Other topic",
            "model_identity",
            latest.name,
            str(tmp_path),
            "https://",
            "allow_download",
            "a" * 64,
        )
    )
    assert hashes(tmp_path) == initial


@pytest.mark.parametrize(
    "kwargs",
    [
        {"question": "Changed"},
        {"user_id": "other"},
        {"project_id": "other"},
        {"publication_years": (2018, 2021)},
        {"paper_sort": "recent"},
        {"require_approval": False},
        {"max_tools": 3},
        {"paper_sources": ("search_openalex",)},
        {"policy": "topic-search-v4"},
    ],
)
def test_other_scope_never_opens_prior_database(tmp_path, monkeypatch, kwargs):
    new = current(tmp_path)
    make_run(tmp_path, **({"policy": "topic-search-v1"} | kwargs))
    real = history._plan

    def check(path, *args):
        assert path == new
        return real(path, *args)

    monkeypatch.setattr(history, "_plan", check)
    result = history.reading_history(new, idle)
    assert not result.suggestions and result.previous_policy is None


@pytest.mark.parametrize(
    "kind",
    ["active", "forged", "provider", "model", "corrupt", "linked", "ahead", "tie", "oversize"],
)
def test_prior_archive_failures_cannot_supply_an_identifier(tmp_path, kind, monkeypatch):
    new = current(tmp_path)
    old = make_run(tmp_path, policy="topic-search-v2")
    if kind in ("forged", "provider", "model"):
        key, value = {
            "forged": ("request", read(old / "request.json") | {"user_id": "elsewhere"}),
            "provider": ("preferred_source", "search_openalex"),
            "model": ("model_identity", "b" * 64),
        }[kind]
        with closing(sqlite3.connect(old / "run.sqlite3")) as db:
            db.execute("UPDATE state SET value=? WHERE key=?", (json.dumps(value), key))
            db.commit()
    elif kind == "corrupt":
        (old / "snapshots.jsonl").write_bytes(b"broken")
    elif kind == "linked":
        # Simulate the filesystem's hardlink signal, including on restricted Windows hosts.
        lstat = Path.lstat

        def linked(path):
            info = lstat(path)
            if path == old / "report.json":
                return SimpleNamespace(st_mode=info.st_mode, st_nlink=2)
            return info

        monkeypatch.setattr(Path, "lstat", linked)
    elif kind == "oversize":
        with (old / "reviews.jsonl").open("ab") as f:
            f.truncate(9 * 1024**2)
    elif kind in ("ahead", "tie"):
        manifest(
            old, finished_at="2025-01-05T00:00:00Z" if kind == "ahead" else "2025-01-04T00:00:00Z"
        )
    result = history.reading_history(new, lambda run_id: run_id == old.name and kind == "active")
    assert result.previous_policy is None and result.suggestions == ()


def test_current_and_mid_read_changes_fail_closed(tmp_path, monkeypatch):
    old = make_run(tmp_path, policy="topic-search-v1")
    new = current(tmp_path)
    real = history.compare_archives

    def replace(*args):
        data = real(*args)
        with (old / "reviews.jsonl").open("ab") as f:
            f.write(b"\n")
        return data

    with monkeypatch.context() as patch:
        patch.setattr(history, "compare_archives", replace)
        with pytest.raises(ValueError, match="变化"):
            history.reading_history(new, idle)
    with pytest.raises(ValueError):
        history.reading_history(new, lambda _: True)
    manifest(new, prompt_version="topic-search-v2")
    with TestClient(
        create_app(Settings(_env_file=None), tmp_path), base_url="http://127.0.0.1"
    ) as api:
        response = api.get(f"/api/runs/{new.name}/reading-history")
        assert response.status_code == 409
        assert str(tmp_path) not in response.text and "Synthetic research" not in response.text


def test_retrieved_new_edition_and_unversioned_snapshots_are_not_recovered(tmp_path):
    make_run(tmp_path, policy="topic-search-v2", version="v1")
    result = history.reading_history(current(tmp_path, empty=False), idle)
    assert result.previous_policy and not result.suggestions and result.unbound == 0
    other = tmp_path / "other"
    other.mkdir()
    make_run(other, policy="topic-search-v2", later_metadata=True)
    result = history.reading_history(current(other), idle)
    assert result.unbound == 2 and not result.suggestions


def test_bounded_validation_and_ambiguous_predecessors(tmp_path, monkeypatch):
    new = current(tmp_path)
    old = make_run(tmp_path, policy="topic-search-v2")
    make_run(tmp_path, policy="topic-search-v1")
    with pytest.raises(ValueError, match="相同"):
        history.reading_history(new, idle)
    manifest(old, finished_at="2025-01-03T00:00:00Z")
    (old / "run.sqlite3").write_bytes(b"broken")
    monkeypatch.setattr(history, "_CHECKS", 1)
    result = history.reading_history(new, idle)
    assert result.limited and not result.suggestions
    monkeypatch.setattr(history, "_WINDOW", 1)
    assert history.reading_history(new, idle).limited
