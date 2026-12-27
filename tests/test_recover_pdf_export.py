"""Interrupt actual graph export with synthetic papers. Never run a model during repair."""

import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

import httpx
import pytest
from test_pdf_launch import prepared as prepared
from test_pdf_review import recorded as recorded

from researchos import service


def snapshot(path: Path):
    return {f.name: sha256(f.read_bytes()).hexdigest() for f in path.iterdir() if f.is_file()}


@pytest.fixture
def interrupted(monkeypatch, request):
    def stop(directory, meta, trace, rows):
        for i, (name, content) in enumerate(rows):
            if i == 3:
                return
            (directory / name).write_bytes(content.encode())

    monkeypatch.setattr(service, "export", stop)
    original = request.getfixturevalue("recorded")
    import recover_pdf_export as tool

    def forbid(*args, **kwargs):
        pytest.fail("Recovery should never run the graph, retrieve or open a provider")

    monkeypatch.setattr(service, "compile_workflow", forbid)
    monkeypatch.setattr(service, "resume_run", forbid)
    monkeypatch.setattr(httpx, "Client", forbid)
    monkeypatch.setattr(tool.LocalCorpus, "with_retrieval", forbid)
    return tool, original


def test_recovery_after_partial_export(interrupted, tmp_path):
    tool, (audit, case, paths, labels, run) = interrupted
    before = snapshot(run)
    options = {"plan": tmp_path / "saved.json"}
    result = tool.recover(run, case, paths, **options)
    assert before == snapshot(run)
    assert result["new_model_requests"] == result["graph_invocations"] == 0
    assert "retrieval.json" in result["missing"] and "plan_versions.json" not in result["missing"]
    done = tool.recover(run, case, paths, apply=True, **options)
    assert done["status"] == "recovered"
    assert audit.review(case, paths, labels, run, **options)["audit_complete"]
    after = snapshot(run)
    assert after["plan_versions.json"] == before["plan_versions.json"]
    assert after["checkpoints.sqlite3"] == before["checkpoints.sqlite3"]
    with pytest.raises(ValueError):
        tool.recover(run, case, paths, apply=True)
    assert after == snapshot(run)


def test_recovery_checks_plan_contents_before_using_its_sibling_launch_history(
    interrupted, tmp_path
):
    from researchos.evaluation.batch import digest_json

    tool, (_, case, paths, _, run) = interrupted
    original = tmp_path / "saved.json"
    plan = json.loads(original.read_bytes())
    changed = {**plan, "max_model_requests": plan["max_model_requests"] + 1}
    changed.pop("plan_sha256")
    alias = tmp_path / "alias.json"
    before = snapshot(run)
    for damaged in (
        b"{}",
        json.dumps({**changed, "plan_sha256": plan["plan_sha256"]}).encode(),
        json.dumps({**changed, "plan_sha256": digest_json(changed)}).encode(),
        original.read_bytes().replace(b"{", b'{"plan_sha256": null,', 1),
    ):
        alias.write_bytes(damaged)
        for apply in (False, True):
            with pytest.raises(ValueError):
                tool.recover(run, case, paths, plan=alias, apply=apply)
            assert snapshot(run) == before
    alias.write_bytes(original.read_bytes())
    assert tool.recover(run, case, paths, plan=alias)["status"] == "ready"
    assert snapshot(run) == before


@pytest.mark.parametrize(
    "kind", ["budget", "index", "absent", "operation", "events", "report", "swapped", "checkpoint"]
)
def test_reject_inconsistent_input_before_changing_run(interrupted, kind):
    tool, (_, case, paths, _, run) = interrupted
    if kind in ("index", "absent", "operation"):
        with closing(sqlite3.connect(run / "run.sqlite3")) as db, db:
            if kind == "index":
                db.execute("UPDATE state SET value='null' WHERE key='pdf_index_sha256'")
            elif kind == "absent":
                db.execute("DELETE FROM state WHERE key='pdf_terminal_export'")
            else:
                db.execute("UPDATE operations SET input_tokens=971 WHERE category='model'")
    elif kind == "events":
        (run / "events.jsonl").write_bytes(b"{}\n")
    elif kind == "report":
        (run / "report.json").write_bytes(b"{}")
    elif kind == "budget":
        path = run.parent / "budget.json"
        path.write_bytes(path.read_bytes() + b" ")
    elif kind == "checkpoint":
        (run / "checkpoints.sqlite3").unlink()
    elif kind == "swapped":
        paths.reverse()
    before = snapshot(run)
    with pytest.raises((ValueError, FileNotFoundError)):
        tool.recover(run, case, paths, apply=True)
    assert before == snapshot(run)
    assert json.loads((run / "manifest.json").read_bytes())["status"] == "running"


def test_interrupt_second_write_and_retry_without_overwriting(interrupted, monkeypatch):
    tool, (audit, case, paths, labels, run) = interrupted
    publish = tool.publish_new_file
    installed = []

    def crash(source, dest):
        if installed:
            raise OSError("simulated disk failure")
        publish(source, dest)
        installed.append(dest)

    with monkeypatch.context() as patch, pytest.raises(OSError, match="simulated disk failure"):
        patch.setattr(tool, "publish_new_file", crash)
        tool.recover(run, case, paths, apply=True)
    assert len(installed) == 1 and installed[0].exists()
    timestamp = installed[0].stat().st_mtime_ns
    result = tool.recover(run, case, paths, apply=True)
    assert (
        installed[0].name not in result["missing"] and installed[0].stat().st_mtime_ns == timestamp
    )
    assert audit.review(case, paths, labels, run)["audit_complete"]


def test_manifest_interruption_reuses_publish_event(interrupted, monkeypatch):
    tool, (audit, case, paths, labels, run) = interrupted

    def crash(*args):
        raise OSError("last write failed")

    with monkeypatch.context() as patch, pytest.raises(OSError, match="last write failed"):
        patch.setattr(service, "write_json", crash)
        tool.recover(run, case, paths, apply=True)
    events = (run / "events.jsonl").read_text(encoding="utf8")
    assert events.count('"event_type":"artifacts_saved"') == 1
    retried = tool.recover(run, case, paths, apply=True)
    assert retried["missing"] == [] and retried["saved_event_reused"]
    assert (run / "events.jsonl").read_text("utf8") == events
    manifest = json.loads((run / "manifest.json").read_bytes())
    assert manifest["recovered_from_terminal"] and manifest["recovery_model_requests"] == 0
    assert audit.review(case, paths, labels, run)["audit_complete"]


def test_original_export_fails_before_first_file(prepared, monkeypatch):
    from test_pdf_plan import receipt

    tool, case, paths, config, out, plan, roles = prepared
    proof = receipt(tool, case)
    tool.run_case(case, paths, config, out, paid=False, receipt=proof, write_plan=plan)

    def fail(*args, **kwargs):
        raise OSError("export disk failure")

    with monkeypatch.context() as patch, pytest.raises(OSError, match="export disk failure"):
        patch.setattr(service, "export", fail)
        tool.run_case(case, paths, config, out, paid=True, receipt=proof, plan=plan)
    import recover_pdf_export as recovery

    run = next(out.glob("*/*/request.json")).parent
    assert not (run / "usage.json").exists() and not (run / "report.json").exists()
    sent = roles.copy()
    result = recovery.recover(run, case, paths, plan=plan, apply=True)
    assert result["status"] == "recovered"
    assert json.loads((run / "usage.json").read_bytes())["model_calls"] == len(roles) == 4
    assert roles == sent
    assert (run / "report.json").is_file()


def test_held_run_lock_prevents_publication(interrupted):
    tool, (_, case, paths, _, run) = interrupted
    with tool.exclusive_run(run), pytest.raises(ValueError):
        tool.recover(run, case, paths, apply=True)
    assert not (run / "report.json").exists()
