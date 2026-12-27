from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

Mode = Literal["offline", "papers", "live"]
MAX_RESEARCH_ROUNDS = 6
DEFAULT_DESKTOP_ROUNDS = 4
DEFAULT_DESKTOP_SEARCHES = 12


class ConfigError(ValueError):
    """A configuration error safe to display in the CLI."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    researchos_mode: Mode = "offline"
    researchos_data_dir: Path = Path(".researchos")
    llm_base_url: str = ""
    llm_model: str = ""
    llm_api_key: SecretStr = SecretStr("")
    openalex_api_key: SecretStr = SecretStr("")
    tavily_api_key: SecretStr = SecretStr("")
    enable_web: bool = False
    enable_long_term_memory: bool = False
    enable_remote_tracing: bool = False
    embedding_model_dir: Path | None = None
    reranker_model_dir: Path | None = None
    max_tool_calls: int = Field(18, ge=1, le=18)
    max_model_calls: int = Field(24, ge=1, le=24)
    max_estimated_tokens: int = Field(500_000, ge=2000, le=2_000_000)
    max_rounds: int = Field(3, ge=1, le=MAX_RESEARCH_ROUNDS)
    max_active_seconds: int = Field(180, gt=0, le=180)
    max_concurrency: int = Field(3, ge=1, le=3)

    def check_model_endpoint(self) -> None:
        try:
            endpoint = urlsplit(self.llm_base_url)
            allowed = endpoint.scheme == "https" or (
                endpoint.scheme == "http" and endpoint.hostname in ("localhost", "127.0.0.1", "::1")
            )
            if not allowed or not endpoint.hostname or endpoint.username or endpoint.password:
                raise ValueError
            if endpoint.port == 0 or endpoint.query or endpoint.fragment:
                raise ValueError
        except ValueError:
            raise ConfigError("LLM_BASE_URL 应为 HTTPS 服务地址或本机 HTTP 地址") from None

    def check_mode(self, mode: Mode) -> None:
        if mode == "live":
            required = {
                "LLM_BASE_URL": self.llm_base_url,
                "LLM_MODEL": self.llm_model,
                "LLM_API_KEY": self.llm_api_key.get_secret_value(),
            }
            missing = [name for name, value in required.items() if not value.strip()]
            if missing:
                raise ConfigError(
                    "live 配置缺少 " + ", ".join(missing) + "。请在 .env 或环境变量中补全模型配置"
                )
            self.check_model_endpoint()
        if self.enable_remote_tracing:
            raise ConfigError("当前阶段要求 ENABLE_REMOTE_TRACING=false")


def load_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        details = "；".join(
            f"{'.'.join(map(str, error['loc'])).upper()} {error['msg']}"
            for error in exc.errors(include_input=False, include_context=False, include_url=False)
        )
        raise ConfigError(details) from None
