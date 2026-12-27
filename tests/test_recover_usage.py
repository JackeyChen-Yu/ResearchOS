"""Recover only measured usage from temporary, local accounting fixtures."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from researchos.evaluation.quality import recover_usage
from researchos.persistence.run import RunStore


@pytest.mark.parametrize("payload", [None, b"{", b"\xff", b"[]", b"{}"])
def test_missing_or_invalid_json_uses_closed_ledger_without_creating_files(
    tmp_path: Path, payload: bytes | None
) -> None:
    directory = tmp_path / "临时 #1"
    directory.mkdir()
    usage = directory / "usage.json"
    if payload is not None:
        usage.write_bytes(payload)
    with closing(RunStore(directory / "run.sqlite3")) as store:
        store.put("shared_counts", {"local": 2, "model": 3, "tokens": 31})
        store.put("active_seconds", 4.75)
        store.reserve("search", "local", 5)
        store.finish("search", "")
        store.reserve("write", "model", 5, tokens=50, token_limit=100)
        store.finish("write", "", input_tokens=11, output_tokens=7)
        expected = {**store.usage(), "active_seconds": 4.75}
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    assert recover_usage(directory, usage) == expected
    # The progress journal knows only the usage path.
    assert recover_usage(None, usage) == expected
    assert expected["model_calls"] == 1 and expected["shared_model_calls"] == 3
    assert expected["token_budget_accounted"] == 31 + 11 + 7
    assert "rounds" not in expected
    assert {p.name: p.read_bytes() for p in directory.iterdir()} == before


def test_live_wal_commit_is_visible_and_missing_token_usage_stays_unknown(tmp_path: Path) -> None:
    with closing(RunStore(tmp_path / "run.sqlite3")) as store:
        store.reserve("unknown", "model", 2, tokens=33, token_limit=100)
        store.finish("unknown", "", status="unknown")
        recovered = recover_usage(tmp_path, None)
        assert recovered["model_calls"] == recovered["unknown_operations"] == 1
        assert recovered["input_tokens"] is recovered["output_tokens"] is None
        assert recovered["token_budget_accounted"] == 33
        assert "active_seconds" not in recovered
        (tmp_path / "usage.json").write_text('{"model_calls": 4}', encoding="utf-8")
        assert recover_usage(tmp_path, None) == {"model_calls": 4}


def test_damaged_timer_does_not_hide_recorded_calls(tmp_path: Path) -> None:
    (tmp_path / "usage.json").write_bytes(b"[" * 10000)
    with closing(RunStore(tmp_path / "run.sqlite3")) as store:
        store.reserve("search", "local", 1)
        store.put("active_seconds", "invalid")
    recovered = recover_usage(tmp_path, None)
    assert recovered["local_tool_calls"] == 1
    assert "active_seconds" not in recovered


@pytest.mark.parametrize("broken", ["missing", "bytes", "schema", "shared"])
def test_unusable_ledger_returns_unknown_without_creating_or_mutating_database(
    tmp_path: Path, broken: str
) -> None:
    db = tmp_path / "run.sqlite3"
    if broken == "bytes":
        db.write_bytes(b"not a SQLite database")
    elif broken == "schema":
        with closing(sqlite3.connect(db)) as connection:
            connection.execute("CREATE TABLE unrelated (id INTEGER)")
    elif broken == "shared":
        with closing(RunStore(db)) as store:
            store.put("shared_counts", ["broken"])
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    assert recover_usage(tmp_path, tmp_path / "usage.json") == {}
    assert recover_usage(None, None) == {}
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
