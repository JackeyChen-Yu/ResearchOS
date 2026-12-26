import pytest

from researchos.cli import main
from researchos.config import ConfigError, load_settings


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
