"""A real local run database is enough to test billing visibility without any model."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest

from researchos.api.usage import public_usage
from researchos.api.views import run_view
from researchos.contracts import Request
from researchos.persistence.run import RunStore
from researchos.persistence.usage import recorded_usage


def setup_run(root: Path, status: str = "completed", **kwargs):
    request = Request(question="Compare", mode="live", max_model_calls=6, max_tools=4, **kwargs)
    (root / "request.json").write_text(request.model_dump_json(), encoding="utf-8")
    (root / "manifest.json").write_text(json.dumps({"status": status}), encoding="utf-8")
    return root / "run.sqlite3"


@pytest.mark.parametrize("damage", ["missing", "files", "schema", "shared", "duplicate", "link"])
def test_unmeasured_is_not_free_and_history_is_read_only(tmp_path, damage, monkeypatch):
    db = setup_run(tmp_path)
    export = tmp_path / "usage.json"
    if damage == "files":
        db.write_bytes(b"invalid")
        export.write_bytes(b"{")
    if damage == "schema":
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE state (key TEXT, value TEXT)")
    if damage == "shared":
        with closing(RunStore(db)) as store:
            store.put("shared_counts", {"model": 1, "model_calls_without_usage": 2})
    if damage == "duplicate":
        export.write_bytes(b'{"model_calls":4,"model_calls":0}')
    if damage == "link":
        with closing(RunStore(db)):
            pass
        peer = tmp_path / "peer"
        try:
            peer.hardlink_to(db)
        except PermissionError:
            # Some Windows sandboxes disallow creating links. Exercise the
            # same rejection using the file metadata reported for two names.
            original = Path.lstat

            def linked(path):
                info = original(path)
                if path == db:
                    return SimpleNamespace(st_mode=info.st_mode, st_nlink=2)
                return info

            monkeypatch.setattr(Path, "lstat", linked)
    before = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    view = run_view(tmp_path, False)
    assert view["usage"]["model_calls"] is view["usage"]["input_tokens"] is None
    assert view["remaining"] == dict(rounds=3, tools=None, models=None)
    assert before == {f.name: f.read_bytes() for f in tmp_path.iterdir()}


def test_wal_during_pause_crash_and_recovery_keeps_external_debits_separate(tmp_path):
    db = setup_run(tmp_path, "awaiting_approval")
    with closing(RunStore(db)) as store:
        assert run_view(tmp_path, False)["remaining"] == dict(rounds=3, tools=4, models=6)
        store.reserve("retry", "model", 6, tokens=20, token_limit=200)
        store.finish("retry", "private")
        store.reserve("next", "model", 6, tokens=20, token_limit=200)
        store.finish("next", "private", input_tokens=10, output_tokens=3)
        store.reserve("lost", "tool", 4)
        store.finish("lost", "private", status="unknown")
        store.reserve("pending", "model", 6, tokens=20, token_limit=200)
        store.reserve("pending2", "tool", 4)
        store.reserve("replayable", "local", 4)
        view = run_view(tmp_path, False)
        assert "private" not in str(view)
        assert view["remaining"] == dict(rounds=3, tools=1, models=3)
        usage = view["usage"]
        assert usage["model_calls"] == 3 and usage["model_calls_without_usage"] == 2
        assert usage["pending_operations"] == 2 and usage["pending_model_calls"] == 1
        assert usage["unknown_operations"] == 1 and usage["token_budget_accounted"] == 53
        assert usage["input_tokens"] is usage["output_tokens"] is None
        assert usage["cost"] is None
        setup_run(tmp_path, "running")
        assert run_view(tmp_path, True)["usage"] == usage
        interrupted = run_view(tmp_path, False)
        assert interrupted["status"] == "incomplete" and interrupted["usage"] == usage
        assert store.recover_pending() == (1, 2)
        recovered = run_view(tmp_path, True)
        assert recovered["usage"]["pending_operations"] == 0
        assert recovered["usage"]["unknown_operations"] == 3
        assert recovered["remaining"] == dict(rounds=3, tools=2, models=3)
        assert not (tmp_path / "usage.json").exists()


@pytest.mark.parametrize("shared_missing", [None, 0, 1])
def test_shared_work_consumes_budget_but_not_new_tokens(tmp_path, shared_missing):
    db = setup_run(tmp_path, strategy="A1")
    with closing(RunStore(db)) as store:
        counts = {"local": 2, "model": 3, "tokens": 34}
        if shared_missing is not None:
            counts["model_calls_without_usage"] = shared_missing
        store.put("shared_counts", counts)
        store.reserve("answer", "model", 6, tokens=50, token_limit=100)
        store.finish("answer", "body", input_tokens=3, output_tokens=0)
        exported = dict(store.usage(), model_calls=0, rounds=1, raw="private")
        (tmp_path / "usage.json").write_text(json.dumps(exported))
    view = run_view(tmp_path, False)
    assert view["remaining"] == dict(rounds=3, tools=2, models=2)
    usage = view["usage"]
    assert usage["model_calls"] == 1 and usage["shared_model_calls"] == 3
    assert usage["shared_model_calls_without_usage"] == shared_missing
    assert usage["input_tokens"] == 3 and usage["output_tokens"] == 0
    assert usage["token_budget_accounted"] == 37
    assert usage["rounds"] is None and "private" not in str(view)


@pytest.mark.parametrize("value", [None, -1, "unreported", 1.25])
def test_sql_partial_or_malformed_tokens_are_not_summed(tmp_path, value):
    db = setup_run(tmp_path)
    with closing(RunStore(db)) as store:
        store.reserve("k", "model", 6, tokens=32, token_limit=200)
        store.finish("k", "", input_tokens=5, output_tokens=3)
        with store.db:
            store.db.execute("UPDATE operations SET output_tokens=?", (value,))
        usage = store.usage()
        assert recorded_usage(tmp_path) == usage
        assert usage["model_calls_without_usage"] == 1
        assert usage["input_tokens"] is usage["output_tokens"] is None


@pytest.mark.parametrize("bad", [None, -1, False, True, 0.5, "2", {}, 2**54])
def test_legacy_json_only_exposes_safe_measured_fields(tmp_path, bad):
    setup_run(tmp_path)
    exported = dict(
        local_tool_calls=2,
        external_tool_calls=bad,
        model_calls=4,
        model_calls_without_usage=0,
        input_tokens=22,
        output_tokens=bad,
        cost="private",
        secret="private",
        pending_operations=bad,
    )
    (tmp_path / "usage.json").write_text(json.dumps(exported))
    view = run_view(tmp_path, False)
    assert "private" not in str(view)
    assert view["remaining"] == dict(rounds=3, models=2, tools=None)
    assert view["usage"]["input_tokens"] is view["usage"]["output_tokens"] is None
    assert view["usage"]["pending_operations"] is view["usage"]["cost"] is None


@pytest.mark.parametrize("status", ["queued", "running", "awaiting_approval", "incomplete"])
def test_in_flight_does_not_inherit_an_old_export(tmp_path, status):
    setup_run(tmp_path, status)
    (tmp_path / "usage.json").write_bytes(b'{"model_calls":0}')
    view = run_view(tmp_path, status in ("queued", "running"))
    assert view["remaining"]["models"] is None


def test_legacy_a1_requires_shared_counts_to_show_remaining(tmp_path):
    setup_run(tmp_path, strategy="A1")
    exported = dict(model_calls=2, local_tool_calls=1, external_tool_calls=0)
    (tmp_path / "usage.json").write_text(json.dumps(exported))
    view = run_view(tmp_path, False)
    assert view["usage"]["model_calls"] == 2
    assert view["remaining"] == dict(rounds=3, tools=None, models=None)


def test_explicit_zero_survives_but_missing_contradictory_or_unsafe_totals_do_not():
    valid = dict(model_calls=1, input_tokens=0, output_tokens=0, model_calls_without_usage=0)
    assert public_usage({}, valid)["input_tokens"] == public_usage({}, valid)["output_tokens"] == 0
    for changes in (
        {"model_calls_without_usage": 1},
        {"model_calls_without_usage": False},
        {"model_calls": 0, "input_tokens": 1},
        {"pending_model_calls": 1},
        {"input_tokens": 2**53 - 1, "output_tokens": 1},
    ):
        usage = public_usage({}, {**valid, **changes})
        assert usage["input_tokens"] is usage["output_tokens"] is None


def settled_pair(root, *, missing=False):
    from researchos.storage import Trace

    db = setup_run(root)
    with closing(RunStore(db)) as store:
        trace = Trace(root.name, root / "events.jsonl", store)
        for index in (1, 2):
            key = f"private-{index}"
            store.reserve(key, "model", 6, tokens=30, token_limit=500)
            pair = dict(input_tokens=index, output_tokens=2)
            if missing and index == 1:
                pair = {}
            store.finish(key, "private", **pair)
            trace.emit(
                "writer",
                "model_finished",
                "ok",
                usage={"model_calls": 1, **pair},
                details={"prompt": "private"},
                once=key,
            )
        exported = {**store.usage(), "active_seconds": 17.25}
        (root / "usage.json").write_text(json.dumps(exported))
    return db


def test_attempts_match_actual_events_not_payloads_or_export_timing(tmp_path):
    settled_pair(tmp_path)
    view = run_view(tmp_path, False)
    assert view["usage"]["active_seconds"] == 17.25
    assert view["model_audit"]["status"] == "matched"
    rows = view["model_audit"]["attempts"]
    assert [(r["event_id"], r["input_tokens"], r["role"]) for r in rows] == [
        (1, 1, "writer"),
        (2, 2, "writer"),
    ]
    assert "private" not in str(view["model_audit"])
    assert "prompt" not in str(view["model_audit"])


def test_attempts_never_count_missing_as_zero_or_keep_waiting_for_a_logged_event(tmp_path):
    db = settled_pair(tmp_path, missing=True)
    audit = run_view(tmp_path, False)["model_audit"]
    assert audit["status"] == "incomplete" and audit["attempts"][0]["input_tokens"] is None
    assert audit["attempts"][1]["input_tokens"] == 2
    setup_run(tmp_path, "running")
    with closing(RunStore(db)) as store:
        store.reserve("pending", "model", 6)
        assert run_view(tmp_path, True)["model_audit"] is None
        interrupted = run_view(tmp_path, False)["model_audit"]
        assert interrupted["status"] == "incomplete"
        last = interrupted["attempts"][-1]
        assert last["outcome"] == "pending" and last["event_id"] is last["duration_ms"] is None
        store.recover_pending()
        assert run_view(tmp_path, False)["model_audit"]["attempts"][-1]["outcome"] == "unknown"


@pytest.mark.parametrize("fault", ["swapped", "foreign", "wrong_id", "stale", "duplicate", "bool"])
def test_attempt_conflicts_cannot_be_hidden_by_identical_aggregate_counts(tmp_path, fault):
    db = settled_pair(tmp_path)
    with closing(sqlite3.connect(db)) as conn, conn:
        if fault == "swapped":
            conn.execute("UPDATE operations SET input_tokens=3-input_tokens")
        elif fault == "stale":
            path = tmp_path / "usage.json"
            path.write_text(json.dumps({**json.loads(path.read_bytes()), "output_tokens": 3}))
        else:
            event = json.loads(conn.execute("SELECT value FROM events WHERE id=1").fetchone()[0])
            if fault == "foreign":
                event["run_id"] = "other"
            elif fault == "wrong_id":
                event["event_id"] = 3
            elif fault == "bool":
                event["usage"]["input_tokens"] = True
            if fault == "duplicate":
                conn.execute("INSERT INTO events VALUES(3, 'other', ?)", (json.dumps(event),))
            else:
                conn.execute("UPDATE events SET value=? WHERE id=1", (json.dumps(event),))
    view = run_view(tmp_path, False)
    assert view["usage"]["input_tokens"] == 3 and view["usage"]["output_tokens"] == 4
    assert view["model_audit"]["status"] == "conflict"
