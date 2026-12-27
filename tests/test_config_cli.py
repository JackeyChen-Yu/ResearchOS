import json

import pytest
from pydantic import ValidationError

from researchos.api.app import CreateRun
from researchos.cli import main
from researchos.config import ConfigError, Settings, load_settings
from researchos.contracts import Request
from researchos.evaluation.dataset import PublicTask


def test_help(capsys):
    with pytest.raises(SystemExit) as exit_info:
        main(["--help"])
    assert exit_info.value.code == 0
    assert "usage: researchos" in capsys.readouterr().out


def test_safe_defaults_and_missing_live_config(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("RESEARCHOS_MODE", "LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    settings = load_settings()
    assert settings.researchos_mode == "offline"
    with pytest.raises(ConfigError, match=r"LLM_API_KEY.*\.env"):
        settings.check_mode("live")


@pytest.mark.parametrize(
    ("field", "minimum", "maximum", "default"),
    [
        ("max_tools", 1, 18, 18),
        ("max_model_calls", 1, 24, 24),
        ("max_estimated_tokens", 2000, 2_000_000, 500_000),
        ("max_active_seconds", 1, 180, 180),
        ("max_concurrency", 1, 3, 3),
        ("max_rounds", 1, 6, 3),
    ],
)
def test_budget_bounds_at_each_entry_point(field, minimum, maximum, default, monkeypatch):
    for key in Settings.model_fields:
        monkeypatch.delenv(key.upper(), raising=False)
    setting = "max_tool_calls" if field == "max_tools" else field
    assert getattr(Settings(_env_file=None), setting) == default
    assert getattr(Request(question="q"), field) == default
    endpoints = [(Settings, setting, {"_env_file": None}), (Request, field, {"question": "q"})]
    if field in ("max_tools", "max_model_calls", "max_rounds"):
        endpoints.append((CreateRun, field, {"question": "q"}))
    for model, name, values in endpoints:
        for boundary in (minimum, maximum):
            assert getattr(model(**values, **{name: boundary}), name) == boundary
        for invalid in (minimum - 1, maximum + 1):
            with pytest.raises(ValidationError):
                model(**values, **{name: invalid})


def test_frozen_evaluation_keeps_stricter_budgets():
    task = dict(
        id="a",
        topic_group="b",
        split="frozen",
        category="synthesis",
        corpus_id="paper",
        question="q",
    )
    assert PublicTask(**task, max_models=4, max_rounds=3)
    for override in ({"max_rounds": 4}, {"max_models": 3}, {"max_models": 25}):
        with pytest.raises(ValidationError):
            PublicTask(**task, **override)


@pytest.mark.parametrize("mode", ["papers", "live"])
def test_environment_alone_never_starts_network_research(mode, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    for key in Settings.model_fields:
        monkeypatch.delenv(key.upper(), raising=False)
    monkeypatch.setenv("RESEARCHOS_MODE", mode)
    monkeypatch.setenv("LLM_BASE_URL", "https://model.example")
    monkeypatch.setenv("LLM_MODEL", "test")
    monkeypatch.setenv("LLM_API_KEY", "dummy-preview-key")
    args = ["run", "--question", "test"]
    assert main(args) == 2
    assert f"--mode {mode}" in capsys.readouterr().err
    assert main([*args, "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "dummy-preview-key" not in output
    preview = json.loads(output)
    assert preview["estimated_cost"] is None
    assert preview["max_model_requests"] == (24 if mode == "live" else 0)
    assert preview["max_external_requests"] == 18
    assert not (tmp_path / "runs").exists()


def test_invalid_configuration_hides_input(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MAX_ROUNDS", "do-not-display-this-value")
    with pytest.raises(ConfigError, match=r"^MAX_ROUNDS ") as error:
        load_settings()
    assert "do-not-display-this-value" not in str(error.value)


def test_cli_reports_invalid_settings_and_missing_live_key(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MAX_ROUNDS", "invalid")
    assert main(["run", "--question", "test"]) == 2
    assert "MAX_ROUNDS" in capsys.readouterr().err
    monkeypatch.delenv("MAX_ROUNDS")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("LLM_MODEL", "deepseek-flash")
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    assert main(["run", "--mode", "live", "--question", "test"]) == 2
    error = capsys.readouterr().err
    assert "LLM_API_KEY" in error and ".env" in error and "offline" not in error
    assert not (tmp_path / "runs").exists()
