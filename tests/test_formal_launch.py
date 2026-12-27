"""Exercise CLI launch guards only with the synthetic two-task holdout fixture."""

import json
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import pytest
from test_check_qasper_batch import frozen as frozen
from test_check_qasper_batch import labels as labels
from test_check_qasper_batch import respond
from test_check_qasper_batch import setup as setup
from test_check_qasper_batch import tool as tool
from test_phase2_live import settings

from researchos.cli import main
from researchos.evaluation import cli, quality
from researchos.evaluation.batch import read_plan, read_record
from researchos.evaluation.progress import batch_status
from researchos.evaluation.recover import recover_archive
from researchos.persistence.sqlite_paths import windows_path
from researchos.storage import write_json


@pytest.fixture
def checked(setup, tool, tmp_path, monkeypatch, capsys):
    data, _, plan, review, args = setup
    path = tmp_path / "ready.json"
    assert tool.main([*args, "--review", str(review), "--write-receipt", str(path)]) == 0
    result = json.loads(capsys.readouterr().out)
    doc = read_record(path)
    assert result["label_receipt_sha256"] == doc["receipt_sha256"]
    assert "PRIVATE" not in path.read_text() and "note" not in doc
    monkeypatch.setattr(cli, "load_settings", settings)
    out = tmp_path / "out"
    base = [
        "eval",
        "--dataset",
        str(data.root),
        "--out-dir",
        str(out),
        "--strategy",
        "A1",
        "--strategy",
        "F",
    ]
    return base, ["--plan", str(plan), "--label-receipt", str(path)], out, path


def test_receipt_requires_complete_decisions_and_cannot_overwrite(tool, setup, tmp_path, capsys):
    data, _, _, review, args = setup
    path = tmp_path / "new.json"
    args += ["--write-receipt", str(path)]
    assert tool.main(args) == 1 and not path.exists()
    for state in ("pending", "issue", "confirmed"):
        raw = read_record(review)
        raw["rows"][0]["decision"] = state
        write_json(review, raw)
        complete = state == "confirmed"
        assert tool.main([*args, "--review", str(review)]) == int(not complete)
        assert path.exists() is complete
    previous = path.read_bytes()
    with pytest.raises(SystemExit):
        tool.main([*args, "--review", str(review)])
    assert previous == path.read_bytes()
    assert "PRIVATE" not in capsys.readouterr().err


def test_incomplete_or_changed_inputs_stop_before_provider(checked, setup, capsys, monkeypatch):
    data, _, plan, review, _ = setup
    base, options, out, path = checked
    monkeypatch.setattr(cli, "evaluate", lambda *a, **k: pytest.fail("provider"))
    for flags in ([], options[:2], options[2:], ["--retry-after", "a" * 32]):
        assert main([*base, *flags, "--allow-paid"]) == 2
    assert main([*base, *options]) == 2
    assert main([*base, *options, "--dry-run"]) == 0
    assert main([*base, "--dry-run"]) == 0
    assert main([*base[:-4], *options, "--allow-paid"]) == 2
    assert main([*base, *options, "--judge", "--allow-paid"]) == 2
    assert main([*base, *options, "--case-id", data.tasks[0].id, "--allow-paid"]) == 2
    original = path.read_bytes()
    for raw in (
        review.read_bytes(),
        original.replace(b'"confirmed": 2', b'"confirmed": 1'),
        original.replace(b'"schema"', b'"schema":"x","schema"'),
    ):
        path.write_bytes(raw)
        assert main([*base, *options, "--allow-paid"]) == 2
    path.write_bytes(original)
    with (data.root / "alignment.json").open("ab") as handle:
        handle.write(b"\n")
    assert main([*base, *options, "--allow-paid"]) == 2
    assert not out.exists()
    assert not list(plan.parent.glob(".researchos-launch-*"))
    assert "PRIVATE" not in capsys.readouterr().err


def test_checked_execution_audits_review_and_blocks_second_launch(
    checked,
    setup,
    tool,
    monkeypatch,
    capsys,
):
    base, options, out, path = checked
    _, _, plan, review, args = setup
    calls = []

    def handler(request):
        calls.append(request.method)
        return respond(request)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(quality.httpx, "Client", lambda **kw: client)
    assert main([*base, *options, "--allow-paid"]) == 0
    result = json.loads(capsys.readouterr().out)
    root = Path(result["output"])
    record = read_record(root / "launch.json")
    assert result["launch_id"] == record["launch_id"]
    assert record["batch_sha256"] == read_plan(plan)["batch_sha256"]
    assert "PRIVATE" not in json.dumps(record)
    assert len(calls) == 14
    assert main([*base, *options, "--allow-paid"]) == 2
    assert result["launch_id"] in capsys.readouterr().err
    assert len(calls) == 14 and len(list(out.iterdir())) == 1
    check = [*args, "--archive", str(root), "--review", str(review)]
    assert tool.main(check) == 0
    audited = json.loads(capsys.readouterr().out)
    assert audited["label_receipt_status"] == "present" and audited["label_review_matches"]
    assert audited["label_receipt_sha256"] == read_record(path)["receipt_sha256"]
    launch = root / "launch.json"
    raw = launch.read_bytes()
    launch.write_bytes(raw + b"\n")
    with pytest.raises(ValueError):
        batch_status(root)
    launch.write_bytes(raw)
    assert batch_status(root)["state"] == "exported"
    with review.open("ab") as handle:
        handle.write(b"\n")
    with pytest.raises(SystemExit):
        tool.main(check)
    assert "PRIVATE" not in capsys.readouterr().err


def test_recovery_requires_exact_launch_receipt(checked, setup, monkeypatch):
    base, options, out, _ = checked
    data, *_ = setup
    client = httpx.Client(transport=httpx.MockTransport(respond))
    with monkeypatch.context() as patch:

        def stop(*args, **kwargs):
            raise OSError("test export interrupted")

        patch.setattr(quality.httpx, "Client", lambda **kw: client)
        patch.setattr(quality, "export_quality", stop)
        assert main([*base, *options, "--allow-paid"]) == 2
    (root,) = out.iterdir()
    launch = root / "launch.json"
    raw = launch.read_bytes()
    launch.unlink()
    with pytest.raises(ValueError):
        recover_archive(root, data.root, dry_run=True)
    launch.write_bytes(raw)
    monkeypatch.setattr(quality.httpx, "Client", lambda **kw: pytest.fail("model"))
    assert recover_archive(root, data.root, dry_run=True)["state"] == "ready"
    assert recover_archive(root, data.root, dry_run=False)["state"] == "exported"
    assert (
        read_record(root / "manifest.json")["launch_sha256"]
        == read_record(root / "progress.json")["launch_sha256"]
    )
    assert launch.read_bytes() == raw
    assert batch_status(root)["new_model_requests"] == 14


def test_deep_task_paths_survive_checkpoint_writes_and_readonly_audit(tool, setup, tmp_path):
    data, options, plan, review, _ = setup
    # The archive root fits in a normal Windows path. The nested report and
    # checkpoints, including their journal suffixes, require extended paths.
    with TemporaryDirectory(dir=windows_path(tmp_path)) as scratch:
        directory = tmp_path / Path(scratch).name
        root = directory / ("测试 #" + "p" * max(10, 200 - len(str(directory))))
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            quality.evaluate(
                root, data, data.tasks, ("A1", "F"), mode="live", client=client, **options
            )
        archive = windows_path(root)
        assert read_record(archive / "manifest.json")["system_errors"] == 0
        entries = (archive / "per_task.jsonl").read_text(encoding="utf-8").splitlines()
        for entry in entries:
            filename = Path(json.loads(entry)["report"])
            report = archive / filename
            assert not filename.is_absolute() and report.is_file() and len(str(report)) > 260
            usage = quality.recover_usage(report.parent, report.parent / "absent.json")
            assert usage["model_calls"] > 0
        summary = tool.inspect_batch(
            data.root, "PRIVATE-reviewer", plan, review=review, archive=root
        )
        assert summary["archive_checked"] and summary["new_model_requests"] == 14
        assert summary["label_receipt_status"] == "missing"


def test_interrupted_call_keeps_claim_and_retry_is_single_use(checked, monkeypatch, capsys):
    base, options, out, _ = checked
    starts = []

    def fail(*args, **kwargs):
        starts.append(True)
        raise ValueError("fixture-interruption")

    monkeypatch.setattr(quality, "execute_public", fail)
    monkeypatch.setattr(quality.httpx, "Client", lambda **kw: nullcontext())
    command = [*base, *options]
    assert main([*command, "--allow-paid"]) == 2
    assert starts == [True]
    first = read_record(next(out.iterdir()) / "launch.json")["launch_id"]
    retry = [*command, "--retry-after", first]
    assert main([*command, "--allow-paid"]) == 2
    assert main([*retry, "--dry-run"]) == 0
    assert main(retry) == 2
    assert len(starts) == 1
    assert main([*retry, "--allow-paid"]) == 2
    assert main([*retry, "--allow-paid"]) == 2
    assert len(starts) == 2 and len(list(out.iterdir())) == 2
    assert "fixture-interruption" in capsys.readouterr().err
