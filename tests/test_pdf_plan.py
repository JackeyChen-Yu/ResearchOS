"""Budget previews use synthetic temp PDFs. No model, network, or real run directory."""

import json
from contextlib import nullcontext
from pathlib import Path

import pytest
from pydantic import SecretStr
from test_pdf_annotations import cli_args, inputs
from test_phase2_live import settings

from researchos.evaluation.batch import digest_json


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "benchmarks"))
    import run_pdf_comparison as tool

    def forbidden(*args, **kwargs):
        pytest.fail("No generation or HTTP client is allowed")

    monkeypatch.setattr(tool, "load_settings", settings)
    monkeypatch.setattr(tool, "execute", forbidden)
    monkeypatch.setattr(tool.httpx, "Client", forbidden)
    return tool


def receipt(runner, case):
    return runner.AnnotationReceipt(
        scope="anchors_only",
        case_sha256=case.fingerprint(),
        annotations_sha256="a" * 64,
        extraction_version=runner.EXTRACTION_VERSION,
        papers=2,
        facts=2,
        conditions=1,
        anchors=4,
        unique_excerpts=2,
    )


def test_neural_plan_detects_batch_drift_before_execution(runner, tmp_path, monkeypatch):
    case, paths = inputs(runner, tmp_path)
    path = tmp_path / "plan.json"
    args = (case, paths, settings(), tmp_path / "out")
    plan = runner.run_case(*args, paid=False, retrieval="rerank", write_plan=path)
    batch = plan["inference"]["reranker"]["batch_size"]
    assert runner.run_case(*args, paid=False, retrieval="rerank", plan=path) == plan
    monkeypatch.setattr("researchos.tools.reranker.BATCH", batch + 1)
    with pytest.raises(ValueError, match="预算计划"):
        runner.run_case(*args, paid=False, retrieval="rerank", plan=path)


def test_private_portable_cli_plan_needs_no_key_and_never_authorizes_execution(
    runner, tmp_path, monkeypatch, capsys
):
    case, paths = inputs(runner, tmp_path)
    config = settings().model_copy(update={"llm_api_key": SecretStr("")})
    monkeypatch.setattr(runner, "load_settings", lambda: config)
    out = tmp_path / "output"
    path = tmp_path / "new" / "plan.json"
    args = [*cli_args(tmp_path, case, paths), "--out-dir", str(out)]
    assert runner.main([*args, "--dry-run", "--write-plan", str(path)]) == 0
    original = path.read_bytes()
    frozen = json.loads(original)
    assert json.loads(capsys.readouterr().out) == frozen
    assert frozen["plan_sha256"] == digest_json(
        {key: value for key, value in frozen.items() if key != "plan_sha256"}
    )
    assert frozen["case_sha256"] == case.fingerprint()
    assert frozen["requires_annotations"] and frozen["receipt_sha256"] is None
    assert frozen["max_model_requests"] == 6 and frozen["max_local_searches"] == 4
    assert frozen["max_estimated_tokens"] == 120_000 and frozen["max_rounds"] == 1
    assert frozen["max_external_retrieval_requests"] == frozen["max_judge_requests"] == 0
    assert not any(
        term in original.decode()
        for term in (
            "Alpha",
            "Beta",
            "0000.000",
            "sample",
            "Heading",
            case.question,
            "deepseek",
            "https:",
            "mock-openalex",
            tmp_path.name,
            "library_ids",
            ".pdf",
        )
    )

    # Same PDFs, different file names, fresh random library IDs and a configured key.
    paths = [p.rename(p.with_name(f"moved-{i}.pdf")) for i, p in enumerate(paths)]
    monkeypatch.setattr(runner, "load_settings", settings)
    args = [*cli_args(tmp_path, case, paths), "--out-dir", str(out)]
    check = [*args, "--plan", str(path)]
    assert runner.main([*check, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out) == frozen
    for command, message in (
        (check, "--allow-paid"),
        ([*check, "--allow"], "--allow-paid"),
        ([*check, "--allow-paid"], "--receipt"),
        ([*args, "--allow-paid", "--write-plan", str(path)], "--dry-run"),
        ([*args, "--dry-run", "--write-plan", str(path)], "拒绝覆盖"),
        ([*check, "--dry-run", "--write-plan", str(path)], "--write-plan"),
    ):
        with pytest.raises(SystemExit, match="2"):
            runner.main(command)
        assert message in capsys.readouterr().err
    assert path.read_bytes() == original and not out.exists()


@pytest.mark.parametrize(
    "drift",
    [
        "question",
        "order",
        "receipt",
        "anchors",
        "retrieval",
        "profile",
        "prompt",
        "extraction",
        "context",
        "llm_model",
        "llm_base_url",
        "max_model_calls",
        "max_tool_calls",
        "max_estimated_tokens",
        "max_active_seconds",
        "max_concurrency",
    ],
)
def test_preview_and_execution_reject_drift_before_output(runner, tmp_path, monkeypatch, drift):
    case, paths = inputs(runner, tmp_path)
    config = settings()
    out, path = tmp_path / "output", tmp_path / "plan.json"
    proof = receipt(runner, case)
    runner.run_case(case, paths, config, out, paid=False, receipt=proof, write_plan=path)
    retrieval = "baseline"
    if drift == "question":
        case = case.model_copy(update={"question": "Changed"})
        proof = receipt(runner, case)
    elif drift == "order":
        case = case.model_copy(update={"papers": case.papers[::-1]})
        paths.reverse()
        proof = receipt(runner, case)
    elif drift == "receipt":
        proof = proof.model_copy(update={"annotations_sha256": "b" * 64})
    elif drift == "anchors":
        proof = proof.model_copy(update={"anchors": 5})
    elif drift == "retrieval":
        retrieval = "rrf"
    elif drift == "profile":
        monkeypatch.setattr(runner, "profile", lambda mode: {"mode": mode, "version": 99})
    elif drift == "prompt":
        monkeypatch.setattr(runner, "COMPARISON_PROMPT_VERSION", "next")
    elif drift == "context":
        monkeypatch.setattr(runner, "CONTEXT_POLICY", "next")
    elif drift == "extraction":
        monkeypatch.setattr(runner, "EXTRACTION_VERSION", runner.EXTRACTION_VERSION + 1)
        proof = receipt(runner, case)
    else:
        change = {
            "llm_model": "other",
            "llm_base_url": config.llm_base_url + "/v2",
            "max_model_calls": 4,
            "max_tool_calls": 2,
            "max_estimated_tokens": 5000,
            "max_active_seconds": 60,
            "max_concurrency": 1,
        }
        config = config.model_copy(update={drift: change[drift]})
    for paid in (False, True):
        with pytest.raises(ValueError, match="重新预览"):
            runner.run_case(
                case, paths, config, out, paid=paid, receipt=proof, retrieval=retrieval, plan=path
            )
    assert not out.exists()


def test_corrupt_extra_and_stale_fields_never_become_inputs(runner, tmp_path, capsys):
    case, paths = inputs(runner, tmp_path)
    case = case.model_copy(update={"purpose": "regression"})
    out, path = tmp_path / "output", tmp_path / "plan.json"
    args = [*cli_args(tmp_path, case, paths), "--out-dir", str(out)]
    assert runner.main([*args, "--dry-run", "--write-plan", str(path)]) == 0
    current = json.loads(capsys.readouterr().out)
    path.unlink()
    for raw in (
        None,
        b"{",
        b"null",
        b"\xff",
        b'{"max_model_requests":1,' + json.dumps(current).encode()[1:],
        json.dumps({**current, "max_rounds": True}).encode(),
        json.dumps({**current, "extra": "PRIVATE"}).encode(),
        json.dumps({**current, "plan_schema": "obsolete"}).encode(),
        json.dumps({**current, "plan_sha256": "0" * 64}).encode(),
    ):
        if raw is not None:
            path.write_bytes(raw)
        with pytest.raises(SystemExit, match="2"):
            runner.main([*args, "--allow-paid", "--plan", str(path)])
        err = capsys.readouterr().err
        assert "重新预览" in err and "PRIVATE" not in err
    assert not out.exists()


def test_effective_page_text_must_match_even_with_the_same_redaction_count(runner, tmp_path):
    case, paths = inputs(runner, tmp_path, first_pages=("test-key-first test-key-later",))
    out, path = tmp_path / "output", tmp_path / "plan.json"
    first = settings().model_copy(update={"llm_api_key": SecretStr("test-key-first")})
    later = settings().model_copy(update={"llm_api_key": SecretStr("test-key-later")})
    frozen = runner.run_case(case, paths, first, out, paid=False, write_plan=path)
    assert frozen["pages_changed_by_redaction"] == 1 and "test-key" not in path.read_text()
    with pytest.raises(ValueError, match="重新预览"):
        runner.run_case(case, paths, later, out, paid=False, plan=path)
    assert not out.exists()


@pytest.mark.parametrize("field", ["question", "title", "page", "credential"])
def test_redaction_warns_before_claim_or_generation(runner, tmp_path, capsys, field):
    marker = "/tmp/PRIVATE" if field != "credential" else "test-secret-PRIVATE"
    tail = f"Control {marker}" if field in ("page", "credential") else "Control"
    case, paths = inputs(runner, tmp_path, first_pages=("First page", tail))
    if field == "question":
        case = case.model_copy(update={"question": f"Study {marker}"})
    elif field == "title":
        paper, other = case.papers
        case = case.model_copy(
            update={"papers": (paper.model_copy(update={"title": marker}), other)}
        )
    config = settings().model_copy(update={"llm_api_key": SecretStr("test-secret-PRIVATE")})
    out, plan = tmp_path / "out", tmp_path / "plan.json"
    args = case, paths, config, out
    proof = receipt(runner, case)
    preview = runner.run_case(*args, receipt=proof, paid=False, write_plan=plan)
    message = capsys.readouterr().err
    assert "脱敏" in message and json.loads(plan.read_bytes()) == preview
    with pytest.raises(ValueError, match="脱敏") as error:
        runner.run_case(*args, receipt=proof, paid=True, plan=plan)
    assert "PRIVATE" not in message + plan.read_text() + str(error.value)
    assert not out.exists() and not list(tmp_path.glob(".researchos-launch-*"))


@pytest.mark.parametrize(
    "config",
    [
        {"llm_model": ""},
        {"llm_model": " model"},
        {"llm_base_url": "https://provider.invalid/?key=PRIVATE"},
        {"llm_base_url": "https://provider.invalid/path "},
    ],
)
def test_plan_needs_unambiguous_provider_settings(runner, tmp_path, config):
    case, paths = inputs(runner, tmp_path)
    path = tmp_path / "plan.json"
    with pytest.raises(ValueError, match="LLM_") as error:
        runner.run_case(
            case,
            paths,
            settings().model_copy(update=config),
            tmp_path,
            paid=False,
            write_plan=path,
        )
    assert "PRIVATE" not in str(error.value) and not path.exists()


def test_checked_plan_is_archived_before_generation_without_replacing_receipt(
    runner, tmp_path, monkeypatch
):
    case, paths = inputs(runner, tmp_path)
    proof = receipt(runner, case)
    out, path = tmp_path / "output", tmp_path / "plan.json"
    args = (case, paths, settings(), out)
    frozen = runner.run_case(*args, paid=False, receipt=proof, write_plan=path)
    with pytest.raises(ValueError, match="--receipt"):
        runner.run_case(*args, paid=True, plan=path)
    with pytest.raises(ValueError, match="重新预览"):
        runner.run_case(*args, paid=False, plan=path)
    assert not out.exists()

    class BeforeGeneration(Exception):
        pass

    def stop(*args, **kwargs):
        raise BeforeGeneration

    monkeypatch.setattr(runner.httpx, "Client", lambda **kwargs: nullcontext())
    monkeypatch.setattr(runner, "execute", stop)
    with pytest.raises(BeforeGeneration):
        runner.run_case(*args, paid=True, receipt=proof, plan=path)
    (budget_path,) = out.glob("*/budget.json")
    budget = json.loads(budget_path.read_bytes())
    assert budget["plan_verified"] is True
    assert budget["plan_sha256"] == frozen["plan_sha256"]
    assert budget["annotations_sha256"] == proof.annotations_sha256
    assert budget["receipt_sha256"] == digest_json(proof.model_dump(mode="json"))
    assert budget["request_sha256"] != frozen["controls_sha256"]
