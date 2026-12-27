"""One-use PDF budgets. All inputs and HTTP responses are temporary test fixtures."""

import json
import shutil
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from httpx import Client, MockTransport, ReadTimeout, Response
from pydantic import SecretStr
from test_library import intercept
from test_pdf_annotations import cli_args
from test_pdf_plan import receipt
from test_pdf_research import model_contract, pdf
from test_phase2_live import settings


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    import run_pdf_comparison as tool

    papers, paths = [], []
    for index, title in enumerate(("Alpha", "Beta")):
        raw = pdf(f"{title} feedback")
        papers.append(dict(arxiv=f"0000.000{index}", title=title, sha256=sha256(raw).hexdigest()))
        path = tmp_path / f"{index}.pdf"
        path.write_bytes(raw)
        paths.append(path)
    case = tool.Case(id="unit", question="Compare feedback", papers=papers)
    config = settings().model_copy(update={"max_model_calls": 4})
    monkeypatch.setattr(tool, "load_settings", lambda: config)
    roles = []
    intercept(monkeypatch, model_contract(roles, assign_facts=True))
    return tool, case, paths, config, tmp_path / "output", tmp_path / "plan.json", roles


def test_holdout_requires_both_receipt_and_plan_and_explicit_reconfirmation(
    prepared, tmp_path, capsys
):
    tool, case, paths, _, out, plan, roles = prepared
    proof = tmp_path / "receipt.json"
    proof.write_text(receipt(tool, case).model_dump_json(), encoding="utf-8")
    args = [*cli_args(tmp_path, case, paths), "--out-dir", str(out), "--receipt", str(proof)]
    checked = [*args, "--plan", str(plan)]

    def rejected(command):
        with pytest.raises(SystemExit, match="2"):
            tool.main(command)
        text = capsys.readouterr().err
        assert "mock-deepseek" not in text and "Alpha" not in text
        return text

    assert "--plan" in rejected([*args, "--allow-paid"])
    assert "--plan" in rejected([*args, "--dry-run", "--retry-after", uuid4().hex])
    assert tool.main([*args, "--dry-run", "--write-plan", str(plan)]) == 0
    preview = json.loads(capsys.readouterr().out)
    before = set(tmp_path.iterdir())
    rejected([*checked, "--dry-run", "--retry-after", uuid4().hex])
    rejected([*checked, "--allow-paid", "--retry-after", ""])
    assert tool.main([*checked, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out) == preview
    assert not roles and before == set(tmp_path.iterdir()) and not out.exists()

    def launch(previous=None):
        retry = ["--retry-after", previous] if previous else []
        assert tool.main([*checked, "--allow-paid", *retry]) == 0
        result = json.loads(capsys.readouterr().out)
        latest = result["launch_id"]
        assert UUID(latest).version == 4 and UUID(latest).hex == latest
        folder = Path(result["output"]).parent
        budget = json.loads((folder / "budget.json").read_bytes())
        assert budget["plan_verified"] and "launch_id" not in budget and "retry_after" not in budget
        assert json.loads((folder / "launch.json").read_bytes()) == {
            "plan_sha256": preview["plan_sha256"],
            "launch_id": latest,
            "retry_after": previous,
        }
        return latest

    first = launch()
    assert first in rejected([*checked, "--allow-paid"])
    assert tool.main([*checked, "--dry-run", "--retry-after", first]) == 0
    assert json.loads(capsys.readouterr().out) == preview
    assert len(roles) == 4 and len(list(out.iterdir())) == 1
    second = launch(first)
    assert second != first
    for mode in ("--dry-run", "--allow-paid"):
        assert second in rejected([*checked, mode, "--retry-after", first])
    assert len(roles) == 8 and len(list(out.iterdir())) == 2
    assert json.loads(plan.read_bytes()) == preview


def test_interruption_cannot_be_replayed_by_renaming_a_regression_plan(prepared, monkeypatch):
    tool, case, paths, config, out, plan, roles = prepared
    case = case.model_copy(update={"purpose": "regression"})
    args = case, paths, config, out
    preview = tool.run_case(*args, paid=False, write_plan=plan)
    copy = plan.with_name("alias.json")
    copy.write_bytes(plan.read_bytes())

    def interrupted(**kwargs):
        (metadata,) = out.glob("*/launch.json")
        assert json.loads(metadata.read_bytes())["plan_sha256"] == preview["plan_sha256"]
        assert metadata.with_name("budget.json").is_file()
        raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(tool.httpx, "Client", interrupted)
        tool.run_case(*args, paid=True, plan=plan)
    (metadata,) = out.glob("*/launch.json")
    first = json.loads(metadata.read_bytes())["launch_id"]
    with pytest.raises(ValueError, match=first):
        tool.run_case(*args, paid=True, plan=copy)
    with pytest.raises(ValueError, match="--plan"):
        tool.run_case(*args, paid=True, retry_after=first)
    assert not roles
    result = tool.run_case(*args, paid=True, plan=plan, retry_after=first)
    assert result["launch_id"] != first and len(roles) == 4
    unplanned = tool.run_case(*args, paid=True)
    assert "launch_id" not in unplanned and len(roles) == 8
    assert not (Path(unplanned["output"]).parent / "launch.json").exists()


def test_preflight_failures_leave_launch_available(prepared, monkeypatch):
    tool, case, paths, config, out, plan, roles = prepared
    proof = receipt(tool, case)
    options = {"receipt": proof, "retrieval": "rerank"}
    tool.run_case(case, paths, config, out, paid=False, write_plan=plan, **options)
    for files, current, message in (
        (paths[::-1], config, "原件"),
        (paths, config.model_copy(update={"llm_api_key": SecretStr("")}), "LLM_API_KEY"),
        (paths, config.model_copy(update={"max_tool_calls": 1}), "预算计划"),
    ):
        with pytest.raises(ValueError, match=message):
            tool.run_case(case, files, current, out, paid=True, plan=plan, **options)
    monkeypatch.setattr(tool.embedding, "local_encoder", lambda _: object())
    monkeypatch.setattr(
        tool.reranker, "local_reranker", lambda _: pytest.fail("dry run loaded model")
    )
    tool.run_case(case, paths, config, out, paid=False, plan=plan, **options)
    with monkeypatch.context() as patch:

        def missing(_):
            raise tool.embedding.EmbeddingError("missing weights")

        patch.setattr(tool.reranker, "local_reranker", missing)
        with pytest.raises(ValueError, match="missing weights"):
            tool.run_case(case, paths, config, out, paid=True, plan=plan, **options)
    assert not roles and not out.exists()
    from test_probe_depth import Encoder, Scorer

    monkeypatch.setattr(tool.embedding, "local_encoder", lambda _: Encoder())
    monkeypatch.setattr(tool.reranker, "local_reranker", lambda _: Scorer())
    result = tool.run_case(case, paths, config, out, paid=True, plan=plan, **options)
    assert result["launch_id"] and len(roles) == 4


@pytest.fixture
def tracked(prepared):
    import audit_pdf_launches as audit

    tool, case, paths, config, out, plan, roles = prepared
    proof = receipt(tool, case)
    preview = tool.run_case(case, paths, config, out, receipt=proof, paid=False, write_plan=plan)

    def launch(previous=None, folder=out):
        return tool.run_case(
            case, paths, config, folder, receipt=proof, paid=True, plan=plan, retry_after=previous
        )

    return audit, plan, out, launch, roles, preview, tool


def test_inventory_counts_claims_once_and_never_changes_archives(tracked, capsys):
    audit, plan, out, launch, roles, *_ = tracked
    cli = ["--plan", str(plan), "--out-dir", str(out)]
    assert audit.main(cli) == 1
    row = json.loads(capsys.readouterr().out)
    assert not out.exists() and row["attempts"] == 0 and row["totals"]["model_calls"] is None
    first = launch()
    second = launch(first["launch_id"])
    before = {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}
    assert audit.main([*cli, "--out-dir", str(out)]) == 0
    raw = capsys.readouterr().out
    assert all(word not in raw for word in (str(out), "Alpha", "feedback", "deepseek", "PRIVATE"))
    report = json.loads(raw)
    assert report["new_model_requests"] == 0 and report["attempts"] == 2
    assert [item["launch_id"] for item in report["launches"]] == [
        first["launch_id"],
        second["launch_id"],
    ]
    assert report["totals"] == {"model_calls": 8, "input_tokens": 160, "output_tokens": 80}
    assert all(
        r["model_audit"] == "matched" and r["budget_ok"] and not r["budget_issues"]
        for r in report["launches"]
    )
    assert before == {p: p.read_bytes() for p in out.rglob("*") if p.is_file()}
    (tail,) = plan.parent.glob(".researchos-launch-*/00000002.json")
    original = tail.read_bytes()
    tail.unlink()
    report = audit.inventory(plan, [out])
    assert report["unlinked_archives"] == 1 and not report["accounting_complete"]
    assert report["totals"]["model_calls"] is None
    tail.write_bytes(original)
    shutil.copytree(Path(first["output"]).parent, out / "copy")
    report = audit.inventory(plan, [out])
    assert report["launches"][0]["state"] == "conflict"
    assert report["attempts"] == 2 and report["totals"]["model_calls"] is None
    assert len(roles) == 8


def test_inventory_includes_missing_failed_and_unknown_attempts(tracked, monkeypatch):
    audit, plan, out, launch, roles, preview, tool = tracked
    # A process can disappear after the atomic claim but before creating its archive.
    missing = tool.claim_launch(plan, preview["plan_sha256"])

    sent = []

    def timeout(request):
        sent.append(request)
        raise ReadTimeout("PRIVATE")

    with monkeypatch.context() as patch:
        patch.setattr(
            tool.httpx, "Client", lambda **kw: Client(transport=MockTransport(timeout), **kw)
        )
        uncertain = launch(missing)
    timeout_row = audit.inventory(plan, [out])["launches"][-1]
    assert timeout_row["unknown_operations"] == timeout_row["model_calls"] == len(sent) > 0
    assert len(sent) <= preview["max_model_requests"]
    assert timeout_row["input_tokens"] is None
    denied = MockTransport(lambda request: Response(401))
    with monkeypatch.context() as patch, pytest.raises(ValueError):
        patch.setattr(tool.httpx, "Client", lambda **kw: Client(transport=denied, **kw))
        launch(uncertain["launch_id"])
    failed = audit.inventory(plan, [out])["launches"][-1]
    assert failed["state"] == "failed"
    assert failed["model_calls"] == 1 and failed["input_tokens"] is None
    second = out.parent / "elsewhere"
    launch(failed["launch_id"], second)
    assert audit.inventory(plan, [out])["launches"][-1]["state"] == "missing"
    report = audit.inventory(plan, [out, second])
    assert report["attempts"] == 4 and not report["accounting_complete"]
    assert [r["state"] for r in report["launches"]] == [
        "missing",
        uncertain["status"],
        "failed",
        "completed",
    ]
    assert all(v is None for v in report["totals"].values())
    assert len(roles) == 4 and "PRIVATE" not in json.dumps(report)


def test_inventory_reports_unconfirmed_export_and_ledger_conflicts(tracked):
    audit, plan, out, launch, *_ = tracked
    run = Path(launch()["output"])
    usage = run / "usage.json"
    original = json.loads(usage.read_bytes())
    usage.write_text(json.dumps({**original, "model_calls": 0}))
    report = audit.inventory(plan, [out])
    (row,) = report["launches"]
    assert row["usage_source"] == "conflict" and report["unknown_usage"] == 1
    assert row["model_calls"] is None and row["state"] == "completed"
    usage.unlink()
    report = audit.inventory(plan, [out])
    row = report["launches"][0]
    assert row["usage_source"] == "ledger" and row["model_calls"] == 4
    assert not report["accounting_complete"] and row["model_audit"] == "incomplete"
    (run / "run.sqlite3").unlink()
    report = audit.inventory(plan, [out])
    assert report["launches"][0]["usage_source"] == "unknown"
    assert report["totals"]["model_calls"] is None and not (run / "run.sqlite3").exists()


@pytest.mark.parametrize("damage", ["dropped", "swapped", "foreign", "budget_pin"])
def test_inventory_requires_each_operation_and_its_own_event(tracked, damage):
    audit, plan, out, launch, *_ = tracked
    first = launch()
    run = Path(first["output"])
    db = run / "run.sqlite3"
    if damage == "foreign":
        second = Path(launch(first["launch_id"])["output"])
        shutil.copyfile(second / "run.sqlite3", db)
    else:
        with closing(sqlite3.connect(db)) as ledger, ledger:
            if damage == "budget_pin":
                ledger.execute("UPDATE state SET value='null' WHERE key='pdf_budget_sha256'")
            elif damage == "dropped":
                (run / "usage.json").unlink()
                ledger.execute(
                    "DELETE FROM operations WHERE rowid = "
                    "(SELECT min(rowid) FROM operations WHERE category = 'model')"
                )
            else:
                # Totals still match, but a valid event cannot cover a different operation.
                ledger.execute(
                    "UPDATE operations SET input_tokens=input_tokens + "
                    "CASE WHEN rowid=(SELECT min(rowid) FROM operations WHERE category='model') "
                    "THEN 1 ELSE -1 END WHERE rowid IN "
                    "(SELECT rowid FROM operations WHERE category='model' ORDER BY rowid LIMIT 2)"
                )
    report = audit.inventory(plan, [out])
    row = report["launches"][0]
    assert row["model_audit"] == row["usage_source"] == "conflict"
    assert row["state"] == "completed" and not report["accounting_complete"]
    assert all(n is None for n in report["totals"].values())
    if damage == "foreign":
        assert report["launches"][1]["model_audit"] == "matched"


def test_inventory_never_confirms_an_over_limit_or_empty_ledger(tracked):
    audit, plan, out, launch, *_ = tracked
    run = Path(launch()["output"])
    (run / "usage.json").unlink()
    (run / "events.jsonl").unlink()
    db = run / "run.sqlite3"
    with closing(sqlite3.connect(db)) as ledger, ledger:
        ledger.execute(
            "INSERT INTO operations "
            "(key,category,status,reserved_tokens,input_tokens,output_tokens) "
            "VALUES ('extra','model','done',30,20,10)"
        )
    report = audit.inventory(plan, [out])
    row = report["launches"][0]
    assert row["model_calls"] == 5 and row["budget_ok"] is False
    assert "limit:model_calls" in row["budget_issues"] and not report["accounting_complete"]
    with closing(sqlite3.connect(db)) as ledger, ledger:
        ledger.execute("DELETE FROM operations")
    report = audit.inventory(plan, [out])
    row = report["launches"][0]
    assert row["budget_ok"] is None and not report["accounting_complete"]
    assert "unknown:live_calls" in row["budget_issues"]


def test_missing_historical_binding_never_establishes_complete_accounting(tracked):
    audit, plan, out, launch, *_ = tracked
    run = Path(launch()["output"])
    with closing(sqlite3.connect(run / "run.sqlite3")) as ledger, ledger:
        ledger.execute("DELETE FROM state WHERE key='pdf_budget_sha256'")
    report = audit.inventory(plan, [out])
    row = report["launches"][0]
    assert row["model_calls"] == 4 and row["model_audit"] == "incomplete"
    assert not report["accounting_complete"]


def test_inventory_keeps_pending_requests_when_no_exports_exist(tracked, monkeypatch):
    audit, plan, out, launch, roles, _, tool = tracked

    def interrupt(request):
        raise KeyboardInterrupt

    monkeypatch.setattr(
        tool.httpx, "Client", lambda **kw: Client(transport=MockTransport(interrupt), **kw)
    )
    with pytest.raises(KeyboardInterrupt):
        launch()
    report = audit.inventory(plan, [out])
    (row,) = report["launches"]
    assert not report["accounting_complete"] and not roles
    assert row["state"] == "incomplete" and row["usage_source"] == "ledger"
    assert row["pending_model_calls"] == row["model_calls"] == 1
    assert report["totals"]["input_tokens"] is report["totals"]["output_tokens"] is None
    assert not list(out.rglob("usage.json"))


def test_inventory_rejects_truncated_history_and_modified_plan(tracked, capsys):
    audit, plan, out, _, roles, preview, tool = tracked
    cli = ["--plan", str(plan), "--out-dir", str(out)]
    original = plan.read_bytes()
    plan.write_text(json.dumps({**preview, "retrieval": "PRIVATE"}))
    with pytest.raises(SystemExit, match="2"):
        audit.main(cli)
    plan.write_bytes(original)
    tool.claim_launch(plan, preview["plan_sha256"])
    (record,) = plan.parent.glob(".researchos-launch-*/*.json")
    record.write_text("PRIVATE")
    with pytest.raises(SystemExit, match="2"):
        audit.main(cli)
    assert not roles and not out.exists() and "PRIVATE" not in capsys.readouterr().err
